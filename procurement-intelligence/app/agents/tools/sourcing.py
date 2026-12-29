"""Ferramentas do Agente de Cotação (Phase 5). Reutiliza sourcing, matching e quotation_rounds."""
from datetime import datetime, timedelta, timezone
from typing import Any
from uuid import UUID

from pydantic import Field
from sqlalchemy import select

from app import replenishment as operation
from app.ingestion.stock_tables import TableRow
from app.matching.product_engine import vehicle_overlap
from app.matching.product_normalization import normalize_product
from app.models.entities import (
    AgentExecution,
    CycleSource,
    Product,
    QuotationRound,
    ReplenishmentSupplier,
    new_id,
)
from app.policies.schema import StoreId
from app.pricing.stock_matching import assess_stock, stock_profile
from app.workflows import purchase_cycle as flow
from app.agents.context import AgentContext
from app.agents.supplier_connector import PORTAL_STATUS_MESSAGES, PortalResult
from app.agents.guardrails import (
    validate_store_scope,
    wrap_untrusted_payload,
)
from app.agents.memory import (
    find_product_links,
    get_supplier_memory,
    list_purchase_memory,
    list_supplier_memories,
)
from app.agents.runtime import AgentTool
from app.agents.schemas import StrictModel


class CycleRefArgs(StrictModel):
    loja_id: StoreId | None = None
    ciclo_id: str | None = None


class SupplierHistoryArgs(StrictModel):
    loja_id: StoreId | None = None
    fornecedor_cnpj: str = Field(min_length=8, max_length=18)


class SupplierCodeLookupArgs(StrictModel):
    loja_id: StoreId | None = None
    skus: list[str] = Field(min_length=1, max_length=200)
    fornecedor_cnpj: str | None = None
    ciclo_id: str | None = None


class ImportFileArgs(StrictModel):
    loja_id: StoreId | None = None
    ciclo_id: str
    fornecedor_cnpj: str = Field(min_length=8, max_length=18)
    fonte_id: UUID


class PortalCheckArgs(StrictModel):
    loja_id: StoreId | None = None
    fornecedor: str = Field(default="Real Duas Rodas", min_length=2, max_length=120)
    skus: list[str] = Field(min_length=1, max_length=50)


class MatchCheckArgs(StrictModel):
    loja_id: StoreId | None = None
    demanda: dict[str, Any]
    oferta: dict[str, Any]
    ciclo_id: str | None = None


class RfqDraftArgs(StrictModel):
    loja_id: StoreId | None = None
    ciclo_id: str | None = None
    fornecedores_cnpj: list[str] = Field(min_length=1, max_length=10)
    prazo_dias: int = Field(default=3, ge=1, le=30)
    condicoes: str | None = None


class PendencyArgs(StrictModel):
    loja_id: StoreId | None = None
    ciclo_id: str | None = None
    sku: str | None = None
    fornecedor_cnpj: str | None = None
    tipo: str = Field(min_length=2, max_length=40)
    motivo: str = Field(min_length=3, max_length=500)


def _get_cycle(session, ctx: AgentContext, loja_id: str | None, ciclo_id: str | None):
    target = validate_store_scope(ctx.loja_id, loja_id)
    cid = ciclo_id or ctx.ciclo_id
    if not cid:
        raise ValueError("Nenhum ciclo de compra ativo informado para consulta.")
    return target, ctx.require_cycle(session, cid)


def consultar_lista_compra(ctx: AgentContext, args: CycleRefArgs) -> dict[str, Any]:
    with ctx.db.transaction() as session:
        _, cycle = _get_cycle(session, ctx, args.loja_id, args.ciclo_id)
        view = flow.view(session, cycle)
    active = [row for row in view["linhas"] if row.get("quantidade", 0) > 0]
    ctx.add_evidence("lista_compra", f"Lista do ciclo {view['id']} com {len(active)} itens positivos.")
    return {"ciclo_id": view["id"], "status": view["status"], "itens": active, "versao": view["versao"]}


def listar_fornecedores(ctx: AgentContext, args: CycleRefArgs) -> dict[str, Any]:
    target = validate_store_scope(ctx.loja_id, args.loja_id)
    with ctx.db.transaction() as session:
        registered = [
            {"cnpj": cnpj, "nome": nome}
            for cnpj, nome in session.execute(
                select(ReplenishmentSupplier.cnpj, ReplenishmentSupplier.nome).order_by(ReplenishmentSupplier.nome)
            )
        ]
        memories = {m["fornecedor_cnpj"]: m for m in list_supplier_memories(session, loja_id=target)}
    enriched = []
    for row in registered:
        mem = memories.get(row["cnpj"])
        enriched.append({
            **row,
            "categorias": mem["categorias"] if mem else [],
            "prazo_medio_dias": mem["prazo_medio_dias"] if mem else None,
            "minimo_centavos": mem["minimo_centavos"] if mem else None,
            "condicao_frete": mem["condicao_frete"] if mem else None,
        })
    return {"loja_id": target, "fornecedores": enriched, "total": len(enriched)}


def consultar_historico_fornecedor(ctx: AgentContext, args: SupplierHistoryArgs) -> dict[str, Any]:
    target = validate_store_scope(ctx.loja_id, args.loja_id)
    cnpj = operation.supplier_cnpj(args.fornecedor_cnpj)
    with ctx.db.transaction() as session:
        mem = get_supplier_memory(session, loja_id=target, fornecedor_cnpj=cnpj)
        purchases = list_purchase_memory(session, loja_id=target, fornecedor_cnpj=cnpj, limit=25)
    return {"loja_id": target, "cnpj": cnpj, "memoria_fornecedor": mem, "historico_compras": purchases}


def localizar_codigos_fornecedor(ctx: AgentContext, args: SupplierCodeLookupArgs) -> dict[str, Any]:
    target = validate_store_scope(ctx.loja_id, args.loja_id)
    cnpj = operation.supplier_cnpj(args.fornecedor_cnpj) if args.fornecedor_cnpj else None
    found: dict[str, list[dict[str, Any]]] = {sku: [] for sku in args.skus}
    catalog: dict[str, list[dict[str, Any]]] = {sku: [] for sku in args.skus}
    with ctx.db.transaction() as session:
        if args.ciclo_id:
            ctx.require_cycle(session, args.ciclo_id)
        for sku in args.skus:
            links = find_product_links(
                session, loja_id=target, sku_interno=sku, fornecedor_cnpj=cnpj, ciclo_id=ctx.ciclo_id,
            )
            observed_codes = set()
            for link in links:
                code_key = (link["fornecedor_cnpj"], link["codigo_externo"])
                if code_key in observed_codes:
                    continue
                observed_codes.add(code_key)
                if (link["codigo_externo"] and link["decisao_humana"] and not link["motivo_rejeicao"]
                        and link["tipo_relacao"] == "mesma_peca" and not link["suspenso_por_conflito"]):
                    found[sku].append({
                        "origem": "memoria_loja",
                        "fornecedor_cnpj": link["fornecedor_cnpj"],
                        "codigo_externo": link["codigo_externo"],
                        "marca": link["marca"],
                        "referencia": link["referencia"],
                        "tipo_relacao": link["tipo_relacao"],
                    })
        if cnpj is None:
            for row in session.scalars(select(Product).where(Product.supplier_sku.in_(args.skus))):
                catalog[row.supplier_sku].append({
                    "origem": "catalogo_produtos",
                    "supplier_id": row.supplier_id,
                    "codigo_externo": row.supplier_sku,
                    "marca": row.manufacturer,
                    "referencia": row.manufacturer_code,
                })
    return {"loja_id": target, "codigos_localizados": found, "candidatos_catalogo_para_conferencia": catalog}


def _consultar_fonte_importada(ctx: AgentContext, args: ImportFileArgs, canal: str) -> dict[str, Any]:
    cnpj = operation.supplier_cnpj(args.fornecedor_cnpj)
    with ctx.db.transaction() as session:
        _, cycle = _get_cycle(session, ctx, args.loja_id, args.ciclo_id)
        state = flow.current(session, cycle)
        source = session.get(CycleSource, args.fonte_id.hex)
        if (
            source is None
            or (source.rodada_id, source.cnpj, source.canal) != (cycle.rodada_id, cnpj, canal)
            or not any(item["id"] == source.id for item in state["fontes"])
        ):
            raise ValueError("Fonte vigente não encontrada para a rodada, fornecedor e tipo de documento.")
        offers = [item for item in state["ofertas"] if item["fonte_id"] == source.id]
        ctx.add_evidence("fonte_cotacao", f"Fonte vigente {source.id} da rodada {cycle.rodada_id}.")
        return wrap_untrusted_payload({
            "ciclo_id": cycle.id,
            "rodada_id": cycle.rodada_id,
            "versao": cycle.versao,
            "fonte_id": source.id,
            "ofertas": len(offers),
        })


def importar_tabela(ctx: AgentContext, args: ImportFileArgs) -> dict[str, Any]:
    return _consultar_fonte_importada(ctx, args, "tabela")


def importar_pdf(ctx: AgentContext, args: ImportFileArgs) -> dict[str, Any]:
    return _consultar_fonte_importada(ctx, args, "pdf")


def consultar_ofertas_existentes(ctx: AgentContext, args: CycleRefArgs) -> dict[str, Any]:
    with ctx.db.transaction() as session:
        _, cycle = _get_cycle(session, ctx, args.loja_id, args.ciclo_id)
        state = flow.current(session, cycle)
    payload = wrap_untrusted_payload({"fontes": state.get("fontes", []), "ofertas": state.get("ofertas", [])})
    if payload["alerta_injecao_detectada"]:
        ctx.add_pendency("instrucao_em_cotacao", "Confira o texto externo sinalizado nas fontes da cotação.", ciclo_id=cycle.id)
    data = payload.pop("dados")
    return {"ciclo_id": cycle.id, "rodada_id": cycle.rodada_id, **data, **payload}


def consultar_portal_autorizado(ctx: AgentContext, args: PortalCheckArgs) -> dict[str, Any]:
    target = validate_store_scope(ctx.loja_id, args.loja_id)
    connector = ctx.supplier_connector
    if connector is None:
        result = PortalResult(status="conector_indisponivel")
    else:
        try:
            result = connector.query(loja_id=target, fornecedor=args.fornecedor, skus=tuple(args.skus))
        except TimeoutError:
            result = PortalResult(status="timeout")
    if result.status != "ok":
        ctx.add_pendency(result.status, PORTAL_STATUS_MESSAGES[result.status], fornecedor=args.fornecedor)
    else:
        ctx.add_evidence("portal_fornecedor", f"Consulta de leitura autorizada retornou {len(result.ofertas)} ofertas.")
    return {
        "status": result.status,
        "fornecedor": args.fornecedor,
        "loja_id": target,
        "ofertas": result.model_dump(mode="json")["ofertas"],
        "mensagem": PORTAL_STATUS_MESSAGES.get(result.status),
    }


def _profile_from_dict(data: dict[str, Any], role: str, settings):
    sku = str(data.get("sku") or "SEM-SKU")
    unit = str(data.get("unidade") or "UN")
    desc = str(data.get("descricao") or "")
    fields = {**data, "quantidade_por_embalagem": data.get("embalagem") or data.get("quantidade_por_embalagem")}
    row = TableRow(role, int(data.get("linha") or 1), fields, data.get("aba"))
    return stock_profile(row, (sku, unit), desc, settings)


def buscar_candidatos(ctx: AgentContext, args: CycleRefArgs) -> dict[str, Any]:
    with ctx.db.transaction() as session:
        _, cycle = _get_cycle(session, ctx, args.loja_id, args.ciclo_id)
        state = flow.current(session, cycle)
    by_sku: dict[str, list[dict[str, Any]]] = {}
    for offer in state.get("ofertas", []):
        by_sku.setdefault(offer["sku"], []).append({
            "oferta_id": offer["id"],
            "cnpj": offer["cnpj"],
            "status": offer["status"],
            "preco": offer.get("preco"),
            "saldo": offer.get("saldo"),
            "motivo": offer.get("motivo"),
        })
    return {"ciclo_id": cycle.id, "candidatos_por_sku": by_sku}


def verificar_identidade(ctx: AgentContext, args: MatchCheckArgs) -> dict[str, Any]:
    target = validate_store_scope(ctx.loja_id, args.loja_id)
    left = _profile_from_dict(args.demanda, "demanda", ctx.settings)
    right = _profile_from_dict(args.oferta, "oferta", ctx.settings)
    match = assess_stock(left, right, ctx.settings, {left.key[0]})
    if match is None:
        return {"status": "sem_correspondencia", "identidade": "indeterminada", "evidencias": [], "bloqueios": ["Sem evidência mínima."]}
    with ctx.db.transaction() as session:
        if args.ciclo_id:
            ctx.require_cycle(session, args.ciclo_id)
        links = find_product_links(
            session, loja_id=target, sku_interno=left.key[0],
            ciclo_id=ctx.ciclo_id,
            conflitos_atuais=list(match.blocks),
        )
    if match.blocks:
        return {
            "status": "bloqueado",
            "identidade": "distinta",
            "score": match.score,
            "evidencias": list(match.evidence),
            "bloqueios": list(match.blocks),
            "conflito_prevalece_sobre_memoria": bool(links),
        }
    return {
        "status": match.status,
        "identidade": "mesma" if match.status == "automatico" else "indeterminada",
        "score": match.score,
        "evidencias": list(match.evidence),
        "bloqueios": [],
        "memoria_relacionada": links[:5],
    }


def verificar_aplicacao(ctx: AgentContext, args: MatchCheckArgs) -> dict[str, Any]:
    _resolve_target = validate_store_scope(ctx.loja_id, args.loja_id)
    left = normalize_product({
        "description": str(args.demanda.get("descricao") or ""),
        "vehicle_compatibility": [{"raw": args.demanda.get("aplicacao")}] if args.demanda.get("aplicacao") else [],
    }, ctx.settings)
    right = normalize_product({
        "description": str(args.oferta.get("descricao") or ""),
        "vehicle_compatibility": [{"raw": args.oferta.get("aplicacao")}] if args.oferta.get("aplicacao") else [],
    }, ctx.settings)
    overlap = vehicle_overlap(left, right)
    return {"loja_id": _resolve_target, "compativel": overlap is not False, "conflito_aplicacao": overlap is False}


def verificar_embalagem(ctx: AgentContext, args: MatchCheckArgs) -> dict[str, Any]:
    validate_store_scope(ctx.loja_id, args.loja_id)
    u_dem = str(args.demanda.get("unidade") or "").strip().upper()
    u_ofr = str(args.oferta.get("unidade") or "").strip().upper()
    emb = args.oferta.get("embalagem")
    blocks = []
    if not u_dem or not u_ofr or u_dem != u_ofr:
        blocks.append(f"Divergência de unidade: demanda '{u_dem or '?'}' vs oferta '{u_ofr or '?'}'.")
    if emb is None or int(emb) <= 0:
        blocks.append("Conteúdo da embalagem desconhecido; proibida conversão automática.")
    return {"valida": not blocks, "unidade_demanda": u_dem, "unidade_oferta": u_ofr, "embalagem": emb, "bloqueios": blocks}


def identificar_ofertas_ausentes(ctx: AgentContext, args: CycleRefArgs) -> dict[str, Any]:
    with ctx.db.transaction() as session:
        _, cycle = _get_cycle(session, ctx, args.loja_id, args.ciclo_id)
        state = flow.current(session, cycle)
    rejected = {decision["id"] for decision in state["decisoes"] if decision["estado"] == "recusada"}
    eligible_by_sku: dict[str, set[str]] = {}
    for offer in state.get("ofertas", []):
        if offer.get("status") == "elegivel" and offer["id"] not in rejected:
            eligible_by_sku.setdefault(offer["sku"], set()).add(offer["cnpj"])
    missing, single_source = [], []
    for line in state.get("linhas", []):
        if not line.get("quantidade"):
            continue
        offers = eligible_by_sku.get(line["sku"], set())
        if not offers:
            missing.append(line["sku"])
        elif len(offers) == 1:
            single_source.append(line["sku"])
    responded = {f["cnpj"] for f in state.get("fontes", [])}
    no_response = [c for c in state.get("fornecedores_cnpj", []) if c not in responded]
    if missing:
        ctx.add_pendency("itens_sem_oferta", f"{len(missing)} item(ns) sem oferta elegível.", skus=missing)
    if single_source:
        ctx.add_pendency("oferta_unica", f"{len(single_source)} item(ns) com apenas 1 oferta elegível.", skus=single_source)
    return {
        "ciclo_id": cycle.id,
        "itens_sem_oferta": missing,
        "itens_oferta_unica": single_source,
        "fornecedores_sem_resposta": no_response,
    }


def preparar_solicitacao_cotacao(ctx: AgentContext, args: RfqDraftArgs) -> dict[str, Any]:
    target = validate_store_scope(ctx.loja_id, args.loja_id)
    with ctx.db.transaction() as session:
        _, cycle = _get_cycle(session, ctx, target, args.ciclo_id)
        state = flow.current(session, cycle)
        cnpjs = list(dict.fromkeys(operation.supplier_cnpj(c) for c in args.fornecedores_cnpj))
        suppliers = {
            s.cnpj: s.nome
            for s in session.scalars(select(ReplenishmentSupplier).where(ReplenishmentSupplier.cnpj.in_(cnpjs))).all()
        }
        if suppliers.keys() != set(cnpjs):
            raise ValueError("Selecione fornecedores cadastrados para preparar a cotação.")
        items = [
            {
                "sku": row["sku"],
                "descricao": row["descricao"],
                "quantidade": row["quantidade"],
                "unidade": row["unidade"],
                "marca": row.get("marca"),
                "referencia": row.get("referencia"),
            }
            for row in state.get("linhas", []) if row.get("quantidade", 0) > 0
        ]
        round_record = session.get(QuotationRound, cycle.rodada_id) if cycle.rodada_id else None
        execution = session.get(AgentExecution, ctx.execution_id)
        started = execution.criado_em if execution else datetime.now(timezone.utc)
        if started.tzinfo is None:
            started = started.replace(tzinfo=timezone.utc)
        deadline = round_record.prazo if round_record else (started + timedelta(days=args.prazo_dias)).isoformat()
        drafts = []
        for cnpj in cnpjs:
            name = suppliers[cnpj]
            drafts.append({
                "fornecedor_cnpj": cnpj,
                "fornecedor_nome": name,
                "prazo_resposta": deadline,
                "condicoes": args.condicoes,
                "envio_automatico": False,
                "itens": items,
                "mensagem_rascunho": (
                    f"Olá {name}, solicitamos cotação para {len(items)} item(ns) da loja {target} "
                    f"com prazo até {deadline[:10]}. Informar preço unitário, embalagem, saldo, frete e validade."
                ),
            })
    return {"ciclo_id": cycle.id, "rascunhos": drafts, "aviso": "Rascunhos preparados para revisão humana. Nenhum envio automático realizado."}


def criar_pendencia(ctx: AgentContext, args: PendencyArgs) -> dict[str, Any]:
    target = validate_store_scope(ctx.loja_id, args.loja_id)
    decision_id = new_id()
    entry = {
        "id": decision_id,
        "tipo": args.tipo,
        "motivo": args.motivo,
        "sku": args.sku or "",
        "cnpj": args.fornecedor_cnpj or "",
        "estado": "aberta",
    }
    if args.ciclo_id or ctx.ciclo_id:
        with ctx.db.transaction(write=True) as session:
            _, cycle = _get_cycle(session, ctx, target, args.ciclo_id)
            state = flow.current(session, cycle)
            existing = next((decision for decision in state["decisoes"] if all(
                decision.get(field) == entry[field] for field in ("tipo", "sku", "cnpj", "motivo", "estado")
            )), None)
            if existing:
                entry = existing
            else:
                state["decisoes"].append(entry)
                flow.save(session, cycle, state, ctx.autor, "pendencia_agente", args.motivo)
    ctx.add_pendency(args.tipo, args.motivo, sku=args.sku, cnpj=args.fornecedor_cnpj)
    return {"registrada": True, "pendencia": entry}


SOURCING_TOOLS = [
    AgentTool("consultar_lista_compra", "Consulta a lista de compra ativa do ciclo.", CycleRefArgs, consultar_lista_compra, ("coordenador", "cotacao", "comprador")),
    AgentTool("listar_fornecedores", "Lista fornecedores cadastrados e sua memória comercial na loja.", CycleRefArgs, listar_fornecedores, ("coordenador", "cotacao")),
    AgentTool("consultar_historico_fornecedor", "Consulta condições, respostas e compras anteriores de um fornecedor.", SupplierHistoryArgs, consultar_historico_fornecedor, ("cotacao", "comprador")),
    AgentTool("localizar_codigos_fornecedor", "Localiza códigos externos confirmados para os SKUs na loja.", SupplierCodeLookupArgs, localizar_codigos_fornecedor, ("cotacao",)),
    AgentTool("importar_tabela", "Consulta uma fonte CSV/XLSX já importada na rodada ativa por fonte_id.", ImportFileArgs, importar_tabela, ("cotacao",)),
    AgentTool("importar_pdf", "Consulta um PDF já importado na rodada ativa por fonte_id.", ImportFileArgs, importar_pdf, ("cotacao",)),
    AgentTool("consultar_ofertas_existentes", "Lista ofertas já registradas no ciclo atual.", CycleRefArgs, consultar_ofertas_existentes, ("coordenador", "cotacao", "comprador")),
    AgentTool("consultar_portal_autorizado", "Consulta somente leitura se houver conector autorizado no servidor.", PortalCheckArgs, consultar_portal_autorizado, ("cotacao",)),
    AgentTool("buscar_candidatos", "Agrupa ofertas candidatas por SKU no ciclo.", CycleRefArgs, buscar_candidatos, ("cotacao",)),
    AgentTool("verificar_identidade", "Executa o motor de matching determinístico para validar identidade da peça.", MatchCheckArgs, verificar_identidade, ("cotacao",)),
    AgentTool("verificar_aplicacao", "Verifica compatibilidade de aplicação veicular entre demanda e oferta.", MatchCheckArgs, verificar_aplicacao, ("cotacao",)),
    AgentTool("verificar_embalagem", "Valida unidade e conteúdo comprovado da embalagem.", MatchCheckArgs, verificar_embalagem, ("cotacao",)),
    AgentTool("identificar_ofertas_ausentes", "Identifica SKUs sem oferta, com oferta única e fornecedores sem resposta.", CycleRefArgs, identificar_ofertas_ausentes, ("coordenador", "cotacao")),
    AgentTool("preparar_solicitacao_cotacao", "Prepara rascunhos de solicitação de cotação sem dados internos nem envio.", RfqDraftArgs, preparar_solicitacao_cotacao, ("cotacao",)),
    AgentTool("criar_pendencia", "Registra pendência estruturada para decisão do comprador.", PendencyArgs, criar_pendencia, ("coordenador", "cotacao", "comprador")),
]
