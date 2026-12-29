"""Entrada local da rodada de cotação do Agente Vértice."""
from datetime import timezone
from hashlib import sha256
from typing import Annotated, Any, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, File, Form, HTTPException, Response, UploadFile
from pydantic import AwareDatetime, BaseModel, ConfigDict, Field
from sqlalchemy import select

from app import quotation_rounds as rounds
from app import replenishment as operation
from app.api import dependencies
from app.api.quick_purchase_routes import Config, read_quotes
from app.api.replenishment_routes import DB, Name, Note, pdf_download
from app.models.entities import QuotationRound, QuotationRoundFile, QuotationRoundSupplier, ReplenishmentSupplier, now
from app.pricing.quick_purchase import MAX_OFFERS
from app.storage.repositories import Conflict, Missing

router = APIRouter(
    prefix="/api/reposicoes/{request_id}/rodadas", tags=["Agente de cotação"],
    dependencies=[Depends(dependencies.local_replenishments)],
)


class RoundAction(BaseModel):
    model_config = ConfigDict(extra="forbid")
    versao: int = Field(ge=1)
    autor: Name


class RoundInput(RoundAction):
    prazo: AwareDatetime
    fornecedores_cnpj: list[str] = Field(min_length=1, max_length=rounds.MAX_ROUND_FILES)
    condicoes: Note | None = None


class SupplierAction(RoundAction):
    tipo: Literal["registrar_envio", "sem_oferta", "corrigir_sem_oferta"]
    nota: Note | None = None


class EarlyClose(RoundAction):
    motivo: Note


@router.post("", status_code=201)
def open_round(request_id: UUID, payload: RoundInput, db: DB) -> dict[str, Any]:
    action = "iniciar_rodada"
    cnpjs = [operation.supplier_cnpj(value) for value in payload.fornecedores_cnpj]
    if len(set(cnpjs)) != len(cnpjs):
        raise ValueError("Selecione cada fornecedor uma única vez.")
    with db.transaction(write=True) as session:
        request = operation.get_request(session, request_id.hex)
        rounds.check_legacy(session, request.id)
        operation.check_action(request, action, payload.versao)
        if payload.prazo <= now():
            raise ValueError("Informe um prazo de resposta futuro.")
        if session.scalar(select(QuotationRound.id).where(
            QuotationRound.reposicao_id == request.id, QuotationRound.encerrada_em.is_(None),
        )):
            raise Conflict("Já existe uma rodada de cotação em andamento para esta reposição.")
        suppliers = dict(session.execute(select(
            ReplenishmentSupplier.cnpj, ReplenishmentSupplier.nome,
        ).where(ReplenishmentSupplier.cnpj.in_(cnpjs))).all())
        if set(cnpjs) != suppliers.keys():
            raise ValueError("Selecione fornecedores do cadastro de Reposições.")
        round_record = QuotationRound(reposicao_id=request.id, prazo=payload.prazo.isoformat(), condicoes=payload.condicoes)
        session.add(round_record)
        session.flush()
        session.add_all(QuotationRoundSupplier(
            rodada_id=round_record.id, fornecedor_cnpj=cnpj, fornecedor=suppliers[cnpj],
        ) for cnpj in cnpjs)
        operation.add_event(session, request, action, payload.autor, note=f"Fornecedores selecionados: {len(cnpjs)}.")
        operation.add_event(
            session, request, "preparar_solicitacoes", rounds.AGENT, origin="agente",
            note=f"Preparou {len(cnpjs)} solicitação(ões) para envio manual.",
        )
        return rounds.detail(session, request)


@router.post("/{round_id}/fornecedores/{cnpj}/eventos")
def supplier_event(
    request_id: UUID, round_id: UUID, cnpj: str, payload: SupplierAction, db: DB, settings: Config,
) -> dict[str, Any]:
    cnpj = operation.supplier_cnpj(cnpj)
    sent = payload.tipo == "registrar_envio"
    correction = payload.tipo == "corrigir_sem_oferta"
    action = {"registrar_envio": "registrar_envio_cotacao", "sem_oferta": "registrar_sem_oferta",
              "corrigir_sem_oferta": "corrigir_sem_oferta"}[payload.tipo]
    with db.transaction(write=True) as session:
        request, round_record = rounds.get_active_round(session, request_id.hex, round_id.hex, action, payload.versao)
        supplier = rounds.supplier_response(session, round_record.id, cnpj, "corrigir" if correction else "responder")
        label = f"{supplier.fornecedor} · {supplier.fornecedor_cnpj}"
        if sent:
            if supplier.enviada_em:
                raise Conflict("O envio desta solicitação já foi registrado.")
            supplier.enviada_em = now().astimezone(timezone.utc)
        else:
            if not payload.nota:
                raise ValueError("Registre o retorno do fornecedor informando que não houve oferta.")
            if correction:
                rounds.archive_sources(session, round_record.id, cnpj)
            supplier.resposta = "sem_oferta"
            supplier.respondida_em = now()
            supplier.nota = payload.nota
        note = f"{label}\n{payload.nota}" if payload.nota else label
        operation.add_event(session, request, action, payload.autor, note=note)
        if not sent:
            rounds.finish_round(session, request, round_record, settings)
        return rounds.detail(session, request)


@router.post("/{round_id}/fornecedores/{cnpj}/pdfs")
def receive_pdfs(
    request_id: UUID, round_id: UUID, cnpj: str, db: DB, settings: Config,
    versao: Annotated[int, Form(ge=1)], autor: Annotated[Name, Form()],
    cotacoes: Annotated[list[UploadFile], File()],
    modo: Annotated[Literal["responder", "complementar", "corrigir"], Form()] = "responder",
    motivo: Annotated[Note | None, Form()] = None,
) -> dict[str, Any]:
    cnpj = operation.supplier_cnpj(cnpj)
    action = {"responder": "registrar_pdf_cotacao", "complementar": "complementar_cotacao",
              "corrigir": "corrigir_pdf_cotacao"}[modo]
    if modo != "responder" and not motivo:
        raise ValueError("Informe o motivo para complementar ou corrigir a resposta.")
    with db.transaction() as session:
        _, round_record = rounds.get_active_round(session, request_id.hex, round_id.hex, action, versao)
        rounds.supplier_response(session, round_record.id, cnpj, modo)

    files = []
    for document, contents in read_quotes(settings, cotacoes, [cnpj] * len(cotacoes), total_limit=rounds.MAX_ROUND_BYTES):
        evidence = rounds.issuer_evidence(document.extracted, cnpj, document.filename)
        files.append(QuotationRoundFile(
            rodada_id=round_id.hex, fornecedor_cnpj=cnpj, arquivo_pdf=document.filename, conteudo=contents,
            tamanho=len(contents), linhas=len(document.extracted.itens), sha256=sha256(contents).hexdigest(),
            evidencia=evidence, extracao=document.extracted.model_dump(mode="json"),
        ))
    hashes = {file.sha256 for file in files}
    if len(hashes) != len(files) or len({file.arquivo_pdf.casefold() for file in files}) != len(files):
        raise ValueError("Envie PDFs distintos com nomes diferentes para este fornecedor.")

    with db.transaction(write=True) as session:
        request, round_record = rounds.get_active_round(session, request_id.hex, round_id.hex, action, versao)
        supplier = rounds.supplier_response(session, round_record.id, cnpj, modo)
        if modo == "corrigir":
            rounds.archive_sources(session, round_record.id, cnpj)
        stored = list(session.execute(select(
            QuotationRoundFile.sha256, QuotationRoundFile.tamanho, QuotationRoundFile.linhas,
            QuotationRoundFile.fornecedor_cnpj, QuotationRoundFile.arquivo_pdf,
        ).where(QuotationRoundFile.rodada_id == round_record.id, QuotationRoundFile.arquivada_em.is_(None))))
        if any(row.sha256 in hashes for row in stored):
            raise ValueError("O mesmo PDF já foi anexado a esta rodada.")
        active_names = {row.arquivo_pdf.casefold() for row in stored if row.fornecedor_cnpj == cnpj}
        if any(file.arquivo_pdf.casefold() in active_names for file in files):
            raise ValueError("Use nomes de arquivos diferentes para complementar a cotação.")
        if len(stored) + len(files) > rounds.MAX_ROUND_FILES:
            raise ValueError("Cada rodada pode ter até 10 PDFs.")
        if sum(row.tamanho for row in stored) + sum(file.tamanho for file in files) > rounds.MAX_ROUND_BYTES:
            raise HTTPException(413, "Os PDFs da rodada excedem o limite de 50 MB.")
        if sum(row.linhas for row in stored) + sum(file.linhas for file in files) > MAX_OFFERS:
            raise ValueError(f"Cada rodada pode ter até {MAX_OFFERS} linhas cotadas.")
        supplier.resposta = "com_pdf"
        supplier.respondida_em = now()
        supplier.nota = motivo
        session.add_all(files)
        filenames = ", ".join(file.arquivo_pdf for file in files)
        note = f"{supplier.fornecedor} · {cnpj}. Arquivos: {filenames}."
        operation.add_event(
            session, request, action, autor,
            note=f"{note}\n{motivo}" if motivo else note,
        )
        rounds.finish_round(session, request, round_record, settings)
        return rounds.detail(session, request)


@router.post("/{round_id}/encerrar")
def close_round(
    request_id: UUID, round_id: UUID, payload: EarlyClose, db: DB, settings: Config,
) -> dict[str, Any]:
    action = "encerrar_rodada"
    with db.transaction(write=True) as session:
        request, round_record = rounds.get_active_round(session, request_id.hex, round_id.hex, action, payload.versao)
        operation.add_event(session, request, action, payload.autor, note=payload.motivo)
        rounds.finish_round(session, request, round_record, settings, early_reason=payload.motivo)
        return rounds.detail(session, request)


@router.get("/{round_id}/fontes/{source_id}")
def download_round_file(request_id: UUID, round_id: UUID, source_id: UUID, db: DB) -> Response:
    with db.transaction() as session:
        rounds.get_round(session, request_id.hex, round_id.hex)
        source = session.get(QuotationRoundFile, source_id.hex)
        if not source or source.rodada_id != round_id.hex:
            raise Missing("PDF de cotação não encontrado nesta rodada.")
        return pdf_download(source.conteudo, source.arquivo_pdf)
