"""Revisão humana auditável e exportação interna de exemplos rotulados."""
import json

from sqlalchemy import select

from app.agents.memory.product_links import record_product_link, revoke_product_link
from app.models.entities import AgentProductLink, now
from app.storage.repositories import Conflict
from app.workflows.purchase_cycle import digest
from app.workflows.sourcing import apply_comparability


def resolve_review(session, cycle, state, decision, command):
    offer = next((item for item in state["ofertas"] if item["id"] == decision["id"]), None)
    sku = command.sku_solicitado or decision["sku"]
    line = next((item for item in state["linhas"] if item["sku"] == sku), None)
    if not offer or not line or not command.identidade or command.comparavel_comercialmente is None:
        raise ValueError("Informe a relação entre as peças e a comparabilidade comercial.")
    if offer.get("candidatos"):
        selected = next((candidate for candidate in offer["candidatos"] if candidate["sku"] == sku), None)
        if not selected:
            raise Conflict("Selecione a necessidade entre os candidatos deste documento.")
        normalized = selected["atributos_normalizados"]
        offer.update(sku=sku, matching=selected["matching"], atributos_normalizados=normalized,
                     assinatura_tecnica=digest(normalized), versao_algoritmo="matching-estoque-v1")
        decision["sku"] = sku
    elif sku != decision["sku"]:
        raise Conflict("Esta decisão pertence ao SKU identificado pelo motor.")
    if command.comparavel_comercialmente and command.identidade in {"diferentes", "insuficiente"}:
        raise ValueError("A oferta só é comparável com identidade ou alternativa por aplicação confirmada.")
    if command.autorizar_alternativa and command.identidade != "alternativa":
        raise ValueError("A autorização de alternativa exige selecionar a relação por aplicação.")
    prior = decision.get("vinculo_id")
    if command.comparavel_comercialmente:
        matching = offer.get("matching") or {}
        if not matching or offer.get("status_original", offer["status"]) == "bloqueada":
            raise Conflict("Há bloqueios técnicos. Corrija a documentação ou selecione outra oferta.")
        if command.identidade == "alternativa":
            if not command.autorizar_alternativa or offer.get("alternativa_original", offer.get("alternativa")) != "possivel":
                raise Conflict("A alternativa requer aplicação comprovada e autorização explícita.")
        elif matching["status"] == "bloqueado":
            raise Conflict("A divergência de identidade requer outra oferta ou uma alternativa autorizada.")
        apply_comparability(offer, line["unidade"])
        if not offer["comparavel_comercialmente"]:
            raise Conflict(offer["motivo"])
        if any(item["id"] != offer["id"] and item["status"] == "elegivel" and
               (item["cnpj"], item["sku"]) == (offer["cnpj"], sku) for item in state["ofertas"]):
            raise Conflict("O fornecedor já tem uma oferta elegível para esse SKU. Confira o saldo na origem.")
    else:
        offer["comparavel_comercialmente"] = False
        offer["status"] = offer.get("status_original", offer["status"])
    if command.publicar_vinculo and not (command.identidade == "mesma_peca" and command.comparavel_comercialmente):
        raise ValueError("O vínculo vigente exige mesma peça e comparabilidade confirmada.")
    if command.publicar_vinculo and not offer.get("assinatura_tecnica"):
        raise ValueError("Faltam atributos normalizados para conferir o vínculo em futuras ofertas.")
    if prior:
        revoke_product_link(session, loja_id=cycle.loja_id, link_id=prior, motivo="Revisão substituída.")

    evidence = {
        "decisao_id": decision["id"], "revisao": cycle.versao + 1, "fonte_id": offer["fonte_id"],
        "linha": offer["linha"], "pagina": offer.get("pagina"), "aba": offer.get("aba"),
        "solicitado": {key: line.get(key) for key in ("sku", "descricao", "marca", "referencia", "aplicacao", "unidade")},
        "ofertado": {key: offer.get(key) for key in ("sku_fornecedor", "descricao", "marca", "referencia", "aplicacao", "unidade", "embalagem")},
        "normalizados": offer.get("atributos_normalizados"),
        "assinatura_tecnica": offer.get("assinatura_tecnica"),
        "matching": offer.get("matching"), "versao_algoritmo": offer.get("versao_algoritmo"),
        "decisao_automatica": offer.get("status_original", decision["tipo"]),
        "recomendacao_ia": None, "versao_modelo": None,
        "identidade": command.identidade, "alternativa_autorizada": command.autorizar_alternativa,
        "comparavel_comercialmente": command.comparavel_comercialmente, "situacao_revisao": "humana",
        "motivo": command.motivo, "data": now().isoformat(),
    }
    recorded = record_product_link(
        session, loja_id=cycle.loja_id, sku_interno=line["sku"], fornecedor_cnpj=offer["cnpj"],
        codigo_externo=offer["sku_fornecedor"], marca=offer.get("marca"), referencia=offer.get("referencia"),
        aplicacao=offer.get("aplicacao"), unidade=offer["unidade"], embalagem=offer.get("embalagem"),
        tipo_relacao=command.identidade, escopo="loja_autorizada" if command.publicar_vinculo else "pontual",
        ciclo_id=cycle.id, evidencias=evidence, decisao_humana=command.identidade,
        autor=command.autor, origem="revisao_mvp", motivo_rejeicao=command.motivo if not command.comparavel_comercialmente else None,
    )
    offer.update(
        identidade="mesma" if command.identidade == "mesma_peca" else
        "diferente" if command.identidade in {"diferentes", "alternativa"} else "indeterminada",
        alternativa="autorizada" if command.autorizar_alternativa else offer.get("alternativa_original", "sem_evidencia"),
        revisao_humana=command.identidade, motivo=command.motivo,
    )
    if not command.comparavel_comercialmente:
        state.get("selecao_manual", {}).pop(line["sku"], None)
    decision.update(
        estado="resolvida", responsavel=command.autor, justificativa=command.motivo,
        identidade=command.identidade, comparavel_comercialmente=command.comparavel_comercialmente,
        alternativa_autorizada=command.autorizar_alternativa, vinculo_id=recorded["id"],
        vinculo_publicado=command.publicar_vinculo,
    )


def revoke_review(session, cycle, state, decision, command):
    if decision.get("vinculo_id"):
        revoke_product_link(session, loja_id=cycle.loja_id, link_id=decision["vinculo_id"], motivo=command.motivo)
    offer = next((item for item in state["ofertas"] if item["id"] == decision["id"]), None)
    if offer:
        offer.update(status=offer.get("status_original", decision["tipo"]),
                     motivo=offer.get("motivo_original", decision["motivo"]),
                     identidade=offer.get("identidade_original", "indeterminada"),
                     alternativa=offer.get("alternativa_original", "sem_evidencia"),
                     comparavel_comercialmente=False, revisao_humana=None)
        state.get("selecao_manual", {}).pop(offer["sku"], None)
    decision.update(estado="aberta", responsavel=command.autor, justificativa=command.motivo,
                    identidade=None, comparavel_comercialmente=None, alternativa_autorizada=False,
                    vinculo_publicado=False)


def reviewed_examples_jsonl(session, *, loja_id, autorizacao_confirmada: bool):
    """Exportação interna com allowlist. Mantém os exemplos vigentes e os casos negativos."""
    if autorizacao_confirmada is not True:
        raise PermissionError("A exportação requer autorização para uso dos dados revisados.")
    query = select(AgentProductLink).where(
        AgentProductLink.loja_id == loja_id,
        AgentProductLink.origem == "revisao_mvp",
        AgentProductLink.revogado_em.is_(None),
    ).order_by(AgentProductLink.criado_em, AgentProductLink.id)
    for row in session.scalars(query):
        data = row.evidencias
        if data.get("identidade") == "insuficiente":
            continue
        allowed = ("normalizados", "identidade", "alternativa_autorizada", "comparavel_comercialmente",
                   "versao_algoritmo", "versao_modelo", "decisao_automatica")
        example = {key: data.get(key) for key in allowed}
        example.update(id=row.id, validado_por_humano=True, revisao=data.get("revisao"))
        yield json.dumps(example, ensure_ascii=False, sort_keys=True)
