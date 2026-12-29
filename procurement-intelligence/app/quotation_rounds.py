"""Rodadas do Agente Vértice com respostas registradas pela operação."""
import re
from collections import defaultdict
from datetime import datetime, timedelta
from typing import Any

from sqlalchemy import select, update
from sqlalchemy.orm import Session

from app import replenishment as operation
from app.config import Settings
from app.ingestion.pdf_extractor import Extracted
from app.models.entities import (
    QuotationRound, QuotationRoundFile, QuotationRoundSupplier, Replenishment, ReplenishmentEvent, now,
)
from app.pricing.quick_purchase import Quote, load_demand
from app.storage.repositories import Conflict, Missing

AGENT = "Agente Vértice"
MAX_ROUND_FILES = 10
MAX_ROUND_BYTES = 50 * 1024 * 1024
LATE_SEND_FOLLOW_UP = timedelta(hours=24)
CNPJ_FIELDS = re.compile(
    r"\bCNPJ\b(?P<qualificador>(?:(?!\bCNPJ\b)[^:\r\n])*?):[ \t]*",
    re.I,
)
BUYER_FIELDS = {"cliente", "comprador", "destinatário", "destinatario", "contratante", "solicitante"}
BUYER_STATE_REGISTRATION = re.compile(
    r"[ \t]*[|;][ \t]*(?:IE|Inscri[cç][aã]o[ \t]+Estadual)[ \t]*:[ \t]*"
    r"(?P<number>isent[ao]|[0-9]+(?:[.-][0-9]+)*)[ \t]*$",
    re.I,
)


def issuer_evidence(extracted: Extracted, cnpj: str, filename: str) -> dict[str, Any]:
    """Exige identidade do fornecedor em cada página que fornece linhas à proposta."""
    operation.issuer_evidence(extracted, cnpj, filename)
    pages = sorted({item.page for item in extracted.itens})
    if not pages:
        raise ValueError(f"Nenhuma linha de peça foi extraída de {filename}. Solicite uma cotação pesquisável.")
    for page, content in enumerate(extracted.paginas, 1):
        for line in content.splitlines():
            claims = list(CNPJ_FIELDS.finditer(line))
            for index, claim in enumerate(claims):
                qualifier = claim["qualificador"].strip().casefold()
                party = re.sub(r"^(?:do|da|de)[ \t]+", "", qualifier)
                end = claims[index + 1].start() if index + 1 < len(claims) else len(line)
                value = line[claim.end():end].strip()
                if party in BUYER_FIELDS:
                    if index + 1 < len(claims):
                        value = value.rstrip("|;").rstrip()
                    registration = BUYER_STATE_REGISTRATION.search(value)
                    if registration:
                        number = re.sub(r"[.-]", "", registration["number"])
                        try:
                            operation.supplier_cnpj(number)
                        except ValueError:
                            value = value[:registration.start()]
                    if re.fullmatch(operation.CNPJ_PATTERN, value, re.I | re.ASCII):
                        continue
                    raise ValueError(f"Separe o CNPJ do comprador dos demais dados na página {page} de {filename}.")
                try:
                    identified = operation.supplier_cnpj(value)
                except ValueError as exc:
                    raise ValueError(f"Confira o campo de CNPJ na página {page} de {filename}.") from exc
                if identified != cnpj:
                    raise ValueError(f"CNPJ de filial, matriz ou emissor conflitante na página {page} de {filename}.")
    first_label = None
    for page in pages:
        issuer = operation.SUPPLIER_CNPJ.search(extracted.paginas[page - 1]) if page <= len(extracted.paginas) else None
        if issuer is None:
            raise ValueError(f"Identifique o CNPJ do fornecedor na página {page} com ofertas em {filename}.")
        first_label = first_label or issuer["rotulo"]
    return {
        "cnpj": cnpj, "pagina": pages[0], "paginas": pages, "rotulo": first_label,
        "versao_emissor": operation.ROUND_ISSUER_CHECKS_VERSION,
    }


def round_history(session: Session, request_id: str) -> list[QuotationRound]:
    return list(session.scalars(select(QuotationRound).where(
        QuotationRound.reposicao_id == request_id,
    ).order_by(QuotationRound.criada_em.desc(), QuotationRound.id)))


def check_legacy(session: Session, request_id: str) -> None:
    if session.scalar(select(ReplenishmentEvent.id).where(
        ReplenishmentEvent.reposicao_id == request_id, ReplenishmentEvent.versao == 1,
        ReplenishmentEvent.origem == "ciclo",
    )):
        raise Conflict("Registre a resposta no ciclo estruturado de compras.")


def check_manual_proposal(session: Session, request_id: str) -> None:
    check_legacy(session, request_id)
    if session.scalar(select(QuotationRound.id).where(QuotationRound.reposicao_id == request_id).limit(1)):
        raise Conflict("Use a rodada do agente para registrar as respostas e preparar a proposta.")


def get_round(session: Session, request_id: str, round_id: str) -> QuotationRound:
    round_record = session.get(QuotationRound, round_id)
    if not round_record or round_record.reposicao_id != request_id:
        raise Missing("Rodada de cotação não encontrada.")
    return round_record


def get_active_round(
    session: Session, request_id: str, round_id: str, action: str, version: int,
) -> tuple[Replenishment, QuotationRound]:
    check_legacy(session, request_id)
    request = operation.get_request(session, request_id)
    operation.check_action(request, action, version)
    round_record = get_round(session, request_id, round_id)
    if round_record.encerrada_em:
        raise Conflict("Esta rodada já foi encerrada. Abra outra para receber novas cotações.")
    return request, round_record


def supplier_response(session: Session, round_id: str, cnpj: str, mode: str) -> QuotationRoundSupplier:
    supplier = session.get(QuotationRoundSupplier, (round_id, cnpj))
    if supplier is None:
        raise Missing("Fornecedor não incluído nesta rodada de cotação.")
    if mode == "responder" and supplier.resposta:
        raise Conflict("Já existe uma resposta para este fornecedor. Use o complemento ou a correção.")
    if mode == "corrigir" and not supplier.resposta:
        raise Conflict("Registre uma resposta antes de corrigi-la.")
    if mode == "complementar" and supplier.resposta != "com_pdf":
        raise Conflict("Registre uma cotação em PDF antes de complementá-la.")
    return supplier


def archive_sources(session: Session, round_id: str, cnpj: str) -> None:
    file = QuotationRoundFile
    session.execute(update(file).where(
        file.rodada_id == round_id, file.fornecedor_cnpj == cnpj, file.arquivada_em.is_(None),
    ).values(arquivada_em=now()))


def finish_round(
    session: Session, request: Replenishment, round_record: QuotationRound, settings: Settings,
    *, early_reason: str | None = None,
) -> None:
    recipients = list(session.scalars(select(QuotationRoundSupplier).where(
        QuotationRoundSupplier.rodada_id == round_record.id,
    )))
    waiting = [supplier for supplier in recipients if supplier.resposta is None]
    if waiting and not early_reason:
        return
    files = list(session.scalars(select(QuotationRoundFile).where(
        QuotationRoundFile.rodada_id == round_record.id, QuotationRoundFile.arquivada_em.is_(None),
    ).order_by(QuotationRoundFile.fornecedor_cnpj, QuotationRoundFile.arquivo_pdf, QuotationRoundFile.id)))
    round_record.encerrada_em = now()
    round_record.motivo_encerramento = early_reason
    waiting_note = f" Fornecedores sem retorno: {len(waiting)}." if waiting else ""
    if not files:
        round_record.resultado = "sem_ofertas"
        operation.add_event(
            session, request, "finalizar_sem_ofertas", AGENT, origin="agente",
            note="Nenhuma cotação recebida. Abra outra rodada para continuar." + waiting_note,
        )
        return

    documents = [
        (file.id, Quote(file.fornecedor_cnpj, file.arquivo_pdf, Extracted.model_validate(file.extracao)))
        for file in files
    ]
    suppliers = {row.fornecedor_cnpj: row.fornecedor for row in recipients}
    config = settings.model_copy(update={"llm_url": None, "llm_model": None})
    try:
        report = operation.prepare_report(load_demand(request.lista), documents, suppliers, config,
                                          verify_issuer=issuer_evidence)
    except (ValueError, RuntimeError) as exc:
        raise ValueError(f"O agente não concluiu a análise. A última ação não foi registrada. {exc}") from exc
    report["rodada_id"] = round_record.id
    report["fornecedores_sem_retorno"] = [
        {"fornecedor": supplier.fornecedor, "fornecedor_cnpj": supplier.fornecedor_cnpj} for supplier in waiting
    ]
    eligible = sum(len(order["itens"]) for order in report["pedidos"])
    pending = len(report["pendencias"])
    round_record.resultado = "proposta_gerada" if eligible else "sem_ofertas_elegiveis"
    event = operation.add_event(
        session, request, "salvar_proposta", AGENT, origin="agente", proposal=report,
        note=f"Peças elegíveis: {eligible}. Pendências para conferir: {pending}." + waiting_note,
    )
    round_record.proposta_id = event.id
    session.flush()


def draft_messages(
    request: Replenishment, round_record: QuotationRound, supplier: QuotationRoundSupplier,
    deadline: datetime, *, deadline_passed: bool,
) -> tuple[str, str, str]:
    date_text = deadline.strftime("%d/%m/%Y às %H:%M (UTC%z)")
    conditions = f"\nCondições solicitadas: {round_record.condicoes}\n" if round_record.condicoes else ""
    greeting = f"Olá, {supplier.fornecedor}. Aqui é o time de compras do Vértice, a serviço da {request.loja}. "
    details = (
        "\n\n"
        f"{request.lista}\n{conditions}\n"
        "Por favor, envie um PDF pesquisável e declare o CNPJ do estabelecimento emissor em cada página com itens, "
        "com o rótulo “CNPJ do fornecedor:” seguido do número.\n\n"
        "Informe código, marca, referência ou EAN, quantidade disponível, unidade e conteúdo da embalagem, "
        "preço, validade, prazo de entrega, pedido mínimo, frete e impostos. "
        "Avise também se alguma peça estiver sem oferta."
    )
    late = greeting + "Pode cotar as peças abaixo e informar quando consegue responder?" + details
    on_time = greeting + f"Pode enviar uma cotação para as peças abaixo até {date_text}?" + details
    timing = "" if deadline_passed else f"O prazo solicitado foi {date_text}. "
    reminder = (
        f"Olá, {supplier.fornecedor}. Podemos contar com um retorno sobre a cotação da {request.loja}? "
        f"{timing}Se não houver oferta, por favor nos avise.\n\n{request.lista}"
    )
    return late if deadline_passed else on_time, late, reminder


def detail(session: Session, request: Replenishment) -> dict[str, Any]:
    result = operation.detail(session, request)
    rows = round_history(session, request.id)
    if not rows:
        return {**result, "rodadas": []}
    round_ids = [row.id for row in rows]
    recipients = defaultdict(list)
    for supplier in session.scalars(select(QuotationRoundSupplier).where(
        QuotationRoundSupplier.rodada_id.in_(round_ids),
    ).order_by(QuotationRoundSupplier.fornecedor, QuotationRoundSupplier.fornecedor_cnpj)):
        recipients[supplier.rodada_id].append(supplier)
    attachments = defaultdict(list)
    file = QuotationRoundFile
    for source in session.execute(select(
        file.rodada_id, file.fornecedor_cnpj, file.id, file.arquivo_pdf, file.evidencia, file.arquivada_em,
    ).where(file.rodada_id.in_(round_ids)).order_by(file.arquivo_pdf, file.id)):
        attachments[source.rodada_id, source.fornecedor_cnpj].append({
            "id": source.id, "arquivo_pdf": source.arquivo_pdf, "cnpj_evidencia": source.evidencia,
            "arquivada_em": operation.iso(source.arquivada_em) if source.arquivada_em else None,
        })

    checked_at = now()
    rounds = []
    for row in rows:
        deadline = datetime.fromisoformat(row.prazo)
        suppliers = []
        for supplier in recipients[row.id]:
            active = not row.encerrada_em and not supplier.resposta
            sent_at = datetime.fromisoformat(operation.iso(supplier.enviada_em)) if supplier.enviada_em else None
            late_send = sent_at is not None and sent_at >= deadline
            follow_up_at = sent_at + LATE_SEND_FOLLOW_UP if late_send else deadline
            overdue = bool(active and checked_at >= follow_up_at)
            next_step = None
            if active:
                next_step = "copiar_solicitacao" if not supplier.enviada_em else (
                    "copiar_cobranca" if overdue else "aguardar_resposta"
                )
            draft, late_draft, reminder = draft_messages(
                request, row, supplier, deadline, deadline_passed=(sent_at or checked_at) >= deadline,
            )
            suppliers.append({
                "cnpj": supplier.fornecedor_cnpj, "nome": supplier.fornecedor,
                "enviada_em": sent_at.isoformat() if sent_at else None,
                "acompanhar_em": follow_up_at.isoformat() if active and late_send else None,
                "respondida_em": operation.iso(supplier.respondida_em) if supplier.respondida_em else None,
                "resposta": supplier.resposta or "aguardando", "nota": supplier.nota,
                "prazo_passou": overdue, "proximo_passo": next_step,
                "rascunho_solicitacao": draft,
                "rascunho_solicitacao_tardia": late_draft,
                "rascunho_cobranca": reminder if next_step == "copiar_cobranca" else None,
                "fontes": attachments[supplier.rodada_id, supplier.fornecedor_cnpj],
            })
        rounds.append({
            "id": row.id, "prazo": row.prazo, "condicoes": row.condicoes,
            "criada_em": operation.iso(row.criada_em),
            "encerrada_em": operation.iso(row.encerrada_em) if row.encerrada_em else None,
            "resultado": row.resultado, "motivo_encerramento": row.motivo_encerramento, "proposta_id": row.proposta_id,
            "fornecedores": suppliers,
        })
    return {**result, "rodadas": rounds}
