"""Operação de reposição com histórico e propostas versionadas."""
import re
from collections import defaultdict
from collections.abc import Callable, Mapping, Sequence
from dataclasses import replace
from datetime import datetime, timezone
from decimal import Decimal
from typing import Any

from sqlalchemy import select, union_all
from sqlalchemy.orm import Session

from app.config import Settings
from app.ingestion.pdf_extractor import Extracted
from app.models.entities import (
    QuotationRound, QuotationRoundFile, QuotationRoundSupplier, Replenishment, ReplenishmentEvent,
    ReplenishmentSource, ReplenishmentSourceSupplier, now,
)
from app.normalization.text_normalizer import identity
from app.pricing.quick_purchase import Demand, Offer, Quote, plan, reference_keys
from app.storage.repositories import Conflict, Missing

RECEBIDA = "recebida"
EM_COTACAO = "em_cotacao"
PROPOSTA_PRONTA = "proposta_pronta"
APROVADA = "aprovada"
CONFIRMADA = "confirmada"
ENTREGUE = "entregue"
PROPOSAL_CHECKS_VERSION = 3
ROUND_ISSUER_CHECKS_VERSION = 4
CNPJ_PATTERN = r"[0-9A-Z]{2}\.?[0-9A-Z]{3}\.?[0-9A-Z]{3}/?[0-9A-Z]{4}-?[0-9]{2}"
SUPPLIER_CNPJ = re.compile(
    rf"^[ \t]*(?P<rotulo>CNPJ[ \t]+(?:do[ \t]+)?(?:fornecedor|emitente|emissor)|(?:fornecedor|emitente|emissor)[ \t]+CNPJ)"
    r"[ \t]*:[ \t]*(?P<cnpj>[^\r\n]*)\r?$",
    re.I | re.M | re.ASCII,
)
DIVERGENCE_EVENTS = ("registrar_divergencia", "resolver_divergencia")

TRANSITIONS = {
    "iniciar_cotacao": ({RECEBIDA}, EM_COTACAO),
    "iniciar_rodada": ({RECEBIDA, EM_COTACAO}, EM_COTACAO),
    "preparar_solicitacoes": ({EM_COTACAO}, None),
    "registrar_envio_cotacao": ({EM_COTACAO}, None),
    "registrar_sem_oferta": ({EM_COTACAO}, None),
    "registrar_pdf_cotacao": ({EM_COTACAO}, None),
    "complementar_cotacao": ({EM_COTACAO}, None),
    "corrigir_pdf_cotacao": ({EM_COTACAO}, None),
    "corrigir_sem_oferta": ({EM_COTACAO}, None),
    "encerrar_rodada": ({EM_COTACAO}, None),
    "finalizar_sem_ofertas": ({EM_COTACAO}, None),
    "registrar_contato": ({EM_COTACAO, PROPOSTA_PRONTA, APROVADA, CONFIRMADA}, None),
    "salvar_proposta": ({EM_COTACAO, PROPOSTA_PRONTA}, PROPOSTA_PRONTA),
    "reabrir_cotacao": ({PROPOSTA_PRONTA}, EM_COTACAO),
    "invalidar_aprovacao": ({APROVADA}, EM_COTACAO),
    "aprovar_proposta": ({PROPOSTA_PRONTA}, APROVADA),
    "confirmar_pedidos": ({APROVADA}, CONFIRMADA),
    "registrar_divergencia": ({CONFIRMADA}, None),
    "resolver_divergencia": ({CONFIRMADA}, None),
    "registrar_entrega": ({CONFIRMADA}, ENTREGUE),
}


def supplier_cnpj(value: str) -> str:
    if not re.fullmatch(CNPJ_PATTERN, value.strip(), re.I | re.ASCII):
        raise ValueError("Informe um CNPJ válido para o fornecedor.")
    number = re.sub(r"[./-]", "", value.strip().upper())
    if len(set(number)) == 1:
        raise ValueError("Informe um CNPJ válido para o fornecedor.")
    digits = [ord(character) - ord("0") for character in number]
    for index, weights in (
        (12, (5, 4, 3, 2, 9, 8, 7, 6, 5, 4, 3, 2)),
        (13, (6, 5, 4, 3, 2, 9, 8, 7, 6, 5, 4, 3, 2)),
    ):
        remainder = sum(digit * weight for digit, weight in zip(digits, weights)) % 11
        if digits[index] != (11 - remainder if remainder > 1 else 0):
            raise ValueError("Informe um CNPJ válido para o fornecedor.")
    return number


def issuer_evidence(extracted: Extracted, selected_cnpj: str, filename: str) -> dict[str, Any]:
    declarations = []
    for page, content in enumerate(extracted.paginas, 1):
        declarations.extend(
            (match["cnpj"], {"pagina": page, "rotulo": match["rotulo"]}) for match in SUPPLIER_CNPJ.finditer(content)
        )
    if not declarations:
        raise ValueError(
            f"Não foi possível identificar o CNPJ do emissor em {filename}. Envie uma cotação com o fornecedor identificado."
        )
    try:
        identifiers = {supplier_cnpj(value) for value, _ in declarations}
    except ValueError as exc:
        raise ValueError(f"O campo do emissor em {filename} deve conter um único CNPJ válido.") from exc
    if len(identifiers) > 1:
        raise ValueError(
            f"{filename} contém CNPJs conflitantes para o emissor. Envie uma cotação com o fornecedor identificado."
        )
    if identifiers != {selected_cnpj}:
        raise ValueError(f"O CNPJ do fornecedor em {filename} difere do cadastro selecionado.")
    return {"cnpj": selected_cnpj, **declarations[0][1]}


def duplicate_stock_blocks(offers: Sequence[Offer]) -> dict[int, str]:
    """Segura o saldo de todas as ofertas ligadas pela identidade da peça ou do estoque."""
    by_identity: dict[tuple[str, ...], list[int]] = defaultdict(list)
    for index, offer in enumerate(offers):
        cnpj = offer.quote.supplier
        stock_supplier, stock_code = offer.stock_key
        by_identity[(stock_supplier, "código de estoque", stock_code)].append(index)
        if offer.item.ean_gtin:
            by_identity[(cnpj, "EAN", offer.item.ean_gtin)].append(index)
        for brand, reference in sorted(reference_keys(offer.item)):
            by_identity[(cnpj, "marca/referência", brand, reference)].append(index)

    parents = list(range(len(offers)))

    def component(index: int) -> int:
        while parents[index] != index:
            parents[index] = parents[parents[index]]
            index = parents[index]
        return index

    for members in by_identity.values():
        for index in members[1:]:
            parents[component(index)] = component(members[0])

    source_groups: dict[int, list[int]] = defaultdict(list)
    for index in range(len(offers)):
        source_groups[component(index)].append(index)

    identity_proofs: dict[int, list[str]] = defaultdict(list)
    for (_, kind, *part_ids), sources in by_identity.items():
        if len(sources) > 1:
            identity_proofs[component(sources[0])].append(f"{kind} {' / '.join(part_ids)}")

    blocked: dict[int, str] = {}
    for group, sources in source_groups.items():
        stock_evidence = {(offers[index].stock_key, identity(offers[index].item.original.codigo)) for index in sources}
        if len(stock_evidence) <= 1:
            continue
        cnpj = offers[sources[0]].quote.supplier
        locations = []
        for index in sources:
            offer = offers[index]
            raw = offer.item.original
            sku = f"SKU {raw.codigo}" if raw.codigo else "sem SKU"
            locations.append(f"{offer.quote.filename}, página {raw.page}, linha {raw.row} ({sku})")
        reason = (
            f"Ofertas ligadas no CNPJ {cnpj} ({', '.join(identity_proofs[group])}) têm códigos de estoque diferentes "
            f"ou ausentes. Confirme um saldo único com o fornecedor. Origens: {' · '.join(locations)}."
        )
        for index in sources:
            blocked[index] = reason
    return blocked


def prepare_report(
    demands: Sequence[Demand], documents: Sequence[tuple[str, Quote]], suppliers: Mapping[str, str],
    settings: Settings,
    *, verify_issuer: Callable[[Extracted, str, str], dict[str, Any]] = issuer_evidence,
) -> dict[str, Any]:
    """Valida a origem e prepara o mesmo relatório para ambos os fluxos da reposição."""
    quotes = []
    evidence = {}
    for source_id, document in documents:
        extracted = document.extracted
        evidence[source_id] = verify_issuer(extracted, document.supplier, document.filename)
        terms = extracted.termos.model_copy(update={
            "fornecedor": suppliers[document.supplier], "cnpj_fornecedor": document.supplier,
        })
        quotes.append(replace(document, extracted=extracted.model_copy(update={"termos": terms})))
    report = plan(demands, quotes, settings, commercial_blocks=duplicate_stock_blocks)
    totals: dict[str, Decimal] = defaultdict(Decimal)
    for order in report["pedidos"]:
        cnpj = order["fornecedor"]
        order["fornecedor"] = suppliers[cnpj]
        order["fornecedor_cnpj"] = cnpj
        totals[order["moeda"]] += Decimal(order["subtotal"])
    report["totais_pecas"] = {currency: format(amount, "f") for currency, amount in totals.items()}
    report["cnpj_origem"] = evidence
    report["versao_conferencia"] = PROPOSAL_CHECKS_VERSION
    return report


def get_request(session: Session, request_id: str) -> Replenishment:
    request = session.get(Replenishment, request_id)
    if request is None:
        raise Missing("Reposição não encontrada.")
    return request


def check_action(request: Replenishment, action: str, version: int) -> None:
    if request.versao != version:
        raise Conflict("A reposição foi atualizada. Confira o estado atual antes de continuar.")
    allowed, _ = TRANSITIONS[action]
    if request.status not in allowed:
        raise Conflict("Esta ação não está disponível na etapa atual.")


def add_event(
    session: Session, request: Replenishment, action: str, author: str, *, note: str | None = None,
    proposal: dict[str, Any] | None = None, approved_proposal_id: str | None = None,
    approval: dict[str, Any] | None = None,
    origin: str | None = None,
) -> ReplenishmentEvent:
    if action != "receber_solicitacao":
        _, status = TRANSITIONS[action]
        if status:
            request.status = status
    request.versao += 1
    request.atualizado_em = now()
    event = ReplenishmentEvent(
        reposicao_id=request.id, versao=request.versao, tipo=action, autor=author, nota=note, origem=origin,
        proposta=proposal, proposta_aprovada_id=approved_proposal_id, aprovacao=approval,
    )
    session.add(event)
    session.flush()
    return event


def latest_proposal(session: Session, request: Replenishment) -> ReplenishmentEvent | None:
    if request.status in {RECEBIDA, EM_COTACAO}:
        return None
    return session.scalar(select(ReplenishmentEvent).where(
        ReplenishmentEvent.reposicao_id == request.id,
        ReplenishmentEvent.tipo == "salvar_proposta",
    ).order_by(ReplenishmentEvent.versao.desc()).limit(1))


def get_proposal(session: Session, request_id: str, proposal_id: str) -> ReplenishmentEvent:
    event = session.get(ReplenishmentEvent, proposal_id)
    if not event or event.reposicao_id != request_id or event.tipo != "salvar_proposta":
        raise Missing("Proposta não encontrada.")
    return event


def check_divergence_action(session: Session, request: Replenishment, action: str) -> None:
    latest = session.scalar(select(ReplenishmentEvent.tipo).where(
        ReplenishmentEvent.reposicao_id == request.id,
        ReplenishmentEvent.tipo.in_(DIVERGENCE_EVENTS),
    ).order_by(ReplenishmentEvent.versao.desc()).limit(1))
    has_open = latest == "registrar_divergencia"
    if has_open and action != "resolver_divergencia":
        raise Conflict("Resolva a divergência em aberto antes de registrar outra ou concluir a entrega.")
    if not has_open and action == "resolver_divergencia":
        raise Conflict("Não há divergência em aberto para resolver.")


def iso(timestamp: datetime) -> str:
    return timestamp.replace(tzinfo=timezone.utc).isoformat() if timestamp.tzinfo is None else timestamp.isoformat()


def summary(request: Replenishment) -> dict[str, Any]:
    return {
        "id": request.id, "loja": request.loja, "status": request.status, "versao": request.versao,
        "criado_em": iso(request.criado_em), "atualizado_em": iso(request.atualizado_em),
    }


def proposal_view(session: Session, event: ReplenishmentEvent) -> dict[str, Any]:
    source = ReplenishmentSource
    link = ReplenishmentSourceSupplier
    legacy = select(source.id, source.fornecedor, source.arquivo_pdf, link.fornecedor_cnpj).outerjoin(
        link, link.fonte_id == source.id,
    ).where(
        source.proposta_id == event.id,
    )
    attachment = QuotationRoundFile
    recipient = QuotationRoundSupplier
    agent = select(attachment.id, recipient.fornecedor, attachment.arquivo_pdf, attachment.fornecedor_cnpj).join(
        QuotationRound, QuotationRound.id == attachment.rodada_id,
    ).join(recipient, (recipient.rodada_id == attachment.rodada_id)
            & (recipient.fornecedor_cnpj == attachment.fornecedor_cnpj)).where(
                QuotationRound.proposta_id == event.id, attachment.arquivada_em.is_(None),
            )
    sources = session.execute(union_all(legacy, agent).order_by("fornecedor", "arquivo_pdf"))
    report = event.proposta or {}
    if "fornecedores_sem_retorno" not in report:
        round_id = session.scalar(select(QuotationRound.id).where(QuotationRound.proposta_id == event.id))
        if round_id:
            waiting = session.execute(select(recipient.fornecedor, recipient.fornecedor_cnpj).where(
                recipient.rodada_id == round_id, recipient.resposta.is_(None),
            ).order_by(recipient.fornecedor, recipient.fornecedor_cnpj))
            report = {**report, "fornecedores_sem_retorno": [
                {"fornecedor": supplier, "fornecedor_cnpj": cnpj} for supplier, cnpj in waiting
            ]}
    evidence = report.get("cnpj_origem", {})
    return {
        "id": event.id, "criado_em": iso(event.criado_em), "relatorio": report or event.proposta,
        "conferencia_atual": report.get("versao_conferencia") == PROPOSAL_CHECKS_VERSION
        and (not report.get("rodada_id") or all(
            proof.get("paginas") and proof.get("versao_emissor") == ROUND_ISSUER_CHECKS_VERSION
            for proof in evidence.values()
        )),
        "fontes": [
            {"id": source_id, "fornecedor": supplier, "arquivo_pdf": filename, "fornecedor_cnpj": cnpj,
             "cnpj_evidencia": evidence.get(source_id)}
            for source_id, supplier, filename, cnpj in sources
        ],
    }


def detail(session: Session, request: Replenishment) -> dict[str, Any]:
    # Um limite da versão visível evita misturar um resumo anterior com eventos concorrentes.
    events = list(session.scalars(select(ReplenishmentEvent).where(
        ReplenishmentEvent.reposicao_id == request.id,
        ReplenishmentEvent.versao <= request.versao,
    ).order_by(ReplenishmentEvent.versao.desc())))
    proposal = next(
        (event for event in events if event.tipo == "salvar_proposta"), None,
    ) if request.status not in {RECEBIDA, EM_COTACAO} else None
    latest_divergence = next((event for event in events if event.tipo in DIVERGENCE_EVENTS), None)
    open_divergence = latest_divergence if latest_divergence and latest_divergence.tipo == "registrar_divergencia" else None
    return {
        **summary(request), "lista": request.lista,
        "proposta": proposal_view(session, proposal) if proposal else None,
        "divergencia_aberta": {"id": open_divergence.id, "nota": open_divergence.nota} if open_divergence else None,
        "historico": [
            {"id": event.id, "versao": event.versao, "tipo": event.tipo, "autor": event.autor,
             "origem": event.origem or "operacao",
             "nota": event.nota, "criado_em": iso(event.criado_em), "proposta_aprovada_id": event.proposta_aprovada_id,
             "aprovacao": event.aprovacao}
            for event in events
        ],
    }
