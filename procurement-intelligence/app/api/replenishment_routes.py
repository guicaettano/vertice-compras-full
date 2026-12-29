"""API interna para conduzir reposições e registrar decisões."""
from hashlib import sha256
from typing import Annotated, Any, Literal
from urllib.parse import quote
from uuid import UUID

from fastapi import APIRouter, Depends, File, Form, Response, UploadFile
from pydantic import BaseModel, ConfigDict, Field, StringConstraints
from sqlalchemy import select
from sqlalchemy.orm import Session

from app import quotation_rounds as rounds
from app import replenishment as operation
from app.api import dependencies
from app.api.quick_purchase_routes import Config, read_quotes
from app.models.database import Database
from app.models.entities import (
    QuotationRound, QuotationRoundFile, Replenishment, ReplenishmentEvent, ReplenishmentSource,
    ReplenishmentSourceSupplier, ReplenishmentSupplier, new_id,
)
from app.pricing.quick_purchase import load_demand
from app.storage.repositories import Conflict, Missing
from app.workflows import proposals

router = APIRouter(
    prefix="/api/reposicoes", tags=["Reposições"], dependencies=[Depends(dependencies.local_replenishments)],
)
DB = Annotated[Database, Depends(dependencies.database)]
Name = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=150)]
Note = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=4_000)]


class RequestInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: UUID
    loja: Name
    lista: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=100_000)]
    autor: Name
    nota: Note | None = None


class ActionInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    tipo: Literal[
        "iniciar_cotacao", "registrar_contato", "reabrir_cotacao", "aprovar_proposta",
        "invalidar_aprovacao", "confirmar_pedidos", "registrar_entrega",
        "registrar_divergencia", "resolver_divergencia",
    ]
    versao: int = Field(ge=1)
    autor: Name
    nota: Note | None = None
    pedidos_afetados: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=500)] | None = None
    proposta_id: UUID | None = None
    aprovador: Name | None = None
    condicoes_aprovadas: Note | None = None
    condicoes_conferidas: bool = False
    ciente_das_pendencias: bool = False


class SupplierInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    cnpj: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=18)]
    nome: Name


@router.get("/fornecedores")
def list_suppliers(db: DB) -> list[dict[str, str]]:
    with db.transaction() as session:
        suppliers = session.execute(select(ReplenishmentSupplier.cnpj, ReplenishmentSupplier.nome).order_by(
            ReplenishmentSupplier.nome, ReplenishmentSupplier.cnpj,
        ))
        return [{"cnpj": cnpj, "nome": name} for cnpj, name in suppliers]


@router.post("/fornecedores", status_code=201)
def create_supplier(payload: SupplierInput, db: DB, response: Response) -> dict[str, str]:
    cnpj = operation.supplier_cnpj(payload.cnpj)
    with db.transaction(write=True) as session:
        supplier = session.get(ReplenishmentSupplier, cnpj)
        if supplier is None:
            supplier = ReplenishmentSupplier(cnpj=cnpj, nome=payload.nome)
            session.add(supplier)
        else:
            response.status_code = 200
        return {"cnpj": supplier.cnpj, "nome": supplier.nome}


@router.get("")
def list_requests(db: DB) -> list[dict[str, Any]]:
    with db.transaction() as session:
        requests = session.scalars(select(Replenishment).order_by(
            Replenishment.atualizado_em.desc(), Replenishment.id,
        ))
        return [operation.summary(request) for request in requests]


@router.post("", status_code=201)
def create_request(payload: RequestInput, db: DB, response: Response) -> dict[str, Any]:
    load_demand(payload.lista)
    with db.transaction(write=True) as session:
        request = session.get(Replenishment, payload.id.hex)
        if request:
            initial = session.scalar(select(ReplenishmentEvent).where(
                ReplenishmentEvent.reposicao_id == request.id, ReplenishmentEvent.versao == 1,
            ))
            if (request.loja, request.lista, initial.autor, initial.nota) != (
                payload.loja, payload.lista, payload.autor, payload.nota,
            ):
                raise Conflict("Este identificador já pertence a uma solicitação diferente.")
            response.status_code = 200
        else:
            request = Replenishment(
                id=payload.id.hex, loja=payload.loja, lista=payload.lista, versao=0, status=operation.RECEBIDA,
            )
            session.add(request)
            session.flush()
            operation.add_event(session, request, "receber_solicitacao", payload.autor, note=payload.nota)
        return rounds.detail(session, request)


@router.get("/{request_id}")
def read_request(request_id: UUID, db: DB) -> dict[str, Any]:
    # Usa a mesma trava das mutações para manter versão, histórico e rodada no mesmo estado.
    with db.transaction(write=True) as session:
        return rounds.detail(session, operation.get_request(session, request_id.hex))


@router.post("/{request_id}/propostas")
def make_proposal(
    request_id: UUID, db: DB, settings: Config,
    versao: Annotated[int, Form(ge=1)], autor: Annotated[Name, Form()],
    cotacoes: Annotated[list[UploadFile], File()], fornecedores_cnpj: Annotated[list[str], Form()],
) -> dict[str, Any]:
    action = "salvar_proposta"
    with db.transaction() as session:
        request = operation.get_request(session, request_id.hex)
        operation.check_action(request, action, versao)
        rounds.check_manual_proposal(session, request.id)
        demand = load_demand(request.lista)
        cnpjs = [operation.supplier_cnpj(value) for value in fornecedores_cnpj]
        suppliers = dict(session.execute(select(ReplenishmentSupplier.cnpj, ReplenishmentSupplier.nome).where(
            ReplenishmentSupplier.cnpj.in_(cnpjs),
        )).all())
        if set(cnpjs) != suppliers.keys():
            raise ValueError("Selecione um fornecedor cadastrado para cada PDF.")

    documents = list(read_quotes(settings, cotacoes, cnpjs, total_limit=rounds.MAX_ROUND_BYTES))
    if len({sha256(contents).digest() for _, contents in documents}) != len(documents):
        raise ValueError("O mesmo PDF foi anexado mais de uma vez.")
    keys = {(document.supplier, document.filename.casefold()) for document, _ in documents}
    if len(keys) != len(documents):
        raise ValueError("Para o mesmo fornecedor, envie os arquivos com nomes diferentes.")
    source_ids = [new_id() for _ in documents]
    report = operation.prepare_report(
        demand, [(source_id, document) for source_id, (document, _) in zip(source_ids, documents, strict=True)],
        suppliers, settings,
    )

    with db.transaction(write=True) as session:
        request = operation.get_request(session, request_id.hex)
        operation.check_action(request, action, versao)
        rounds.check_manual_proposal(session, request.id)
        proposal = operation.add_event(session, request, action, autor, proposal=report)
        sources = [
            ReplenishmentSource(
                id=source_id, proposta_id=proposal.id, fornecedor=suppliers[document.supplier],
                arquivo_pdf=document.filename, conteudo=contents,
            )
            for source_id, (document, contents) in zip(source_ids, documents, strict=True)
        ]
        session.add_all(sources)
        session.flush()
        session.add_all(
            ReplenishmentSourceSupplier(fonte_id=source.id, fornecedor_cnpj=document.supplier)
            for source, (document, _) in zip(sources, documents, strict=True)
        )
        session.flush()
        return rounds.detail(session, request)


@router.get("/{request_id}/propostas/{proposal_id}")
def read_proposal(request_id: UUID, proposal_id: UUID, db: DB) -> dict[str, Any]:
    with db.transaction() as session:
        return operation.proposal_view(session, operation.get_proposal(session, request_id.hex, proposal_id.hex))


@router.get("/{request_id}/propostas/{proposal_id}/fontes/{source_id}")
def read_source(request_id: UUID, proposal_id: UUID, source_id: UUID, db: DB) -> Response:
    with db.transaction() as session:
        proposal = operation.get_proposal(session, request_id.hex, proposal_id.hex)
        source = session.get(ReplenishmentSource, source_id.hex)
        if source and source.proposta_id == proposal.id:
            return pdf_download(source.conteudo, source.arquivo_pdf)
        round_source = session.scalar(select(QuotationRoundFile).join(
            QuotationRound, QuotationRound.id == QuotationRoundFile.rodada_id,
        ).where(QuotationRound.proposta_id == proposal.id, QuotationRoundFile.id == source_id.hex,
                QuotationRoundFile.arquivada_em.is_(None)))
        if round_source:
            return pdf_download(round_source.conteudo, round_source.arquivo_pdf)
        raise Missing("PDF de cotação não encontrado.")


def pdf_download(contents: bytes, filename: str) -> Response:
    return Response(contents, media_type="application/pdf", headers={
        "Content-Disposition": f"attachment; filename*=UTF-8''{quote(filename, safe='')}",
        "Cache-Control": "no-store", "X-Content-Type-Options": "nosniff",
    })


@router.post("/{request_id}/eventos")
def record_action(request_id: UUID, payload: ActionInput, db: DB) -> dict[str, Any]:
    with db.transaction(write=True) as session:
        request = operation.get_request(session, request_id.hex)
        if proposals.repeated_approval(session, request, payload):
            return rounds.detail(session, request)
        operation.check_action(request, payload.tipo, payload.versao)
        note = payload.nota
        approved_proposal_id = None
        approval = None
        if payload.tipo == "aprovar_proposta":
            proposal = operation.latest_proposal(session, request)
            if not proposal or not payload.proposta_id or proposal.id != payload.proposta_id.hex:
                raise Conflict("Confira a proposta vigente antes de registrar a aprovação.")
            report = proposal.proposta
            if not report or not report["pedidos"]:
                raise Conflict("A proposta ainda não tem peças elegíveis para aprovação.")
            check_supplier_bindings(session, proposal)
            approval = approval_evidence(payload, has_pending=bool(report["pendencias"]))
            approved_proposal_id = proposal.id
        elif payload.tipo != "iniciar_cotacao" and not payload.nota:
            raise ValueError("Descreva o ocorrido para registrar esta etapa.")

        if payload.tipo == "confirmar_pedidos":
            proposal = operation.latest_proposal(session, request)
            check_supplier_bindings(session, proposal)
            if not session.scalar(select(ReplenishmentEvent.id).where(
                ReplenishmentEvent.reposicao_id == request.id,
                ReplenishmentEvent.tipo == "aprovar_proposta",
                ReplenishmentEvent.proposta_aprovada_id == proposal.id,
                ReplenishmentEvent.aprovacao.is_not(None),
            ).limit(1)):
                raise Conflict("Invalide a aprovação anterior e registre uma nova antes de confirmar os pedidos.")
        elif payload.tipo == "invalidar_aprovacao":
            proposal = operation.latest_proposal(session, request)
            approved_proposal_id = proposal.id if proposal else None
        elif payload.tipo in {*operation.DIVERGENCE_EVENTS, "registrar_entrega"}:
            operation.check_divergence_action(session, request, payload.tipo)
            if payload.tipo == "registrar_divergencia":
                if not payload.pedidos_afetados:
                    raise ValueError("Identifique os pedidos afetados pela divergência.")
                note = f"Pedidos afetados: {payload.pedidos_afetados}\n{payload.nota}"

        event = operation.add_event(
            session, request, payload.tipo, payload.autor,
            note=note, approved_proposal_id=approved_proposal_id, approval=approval,
        )
        if payload.tipo == "aprovar_proposta":
            proposals.generate(session, proposal, event)
        return rounds.detail(session, request)


def check_supplier_bindings(session: Session, proposal: ReplenishmentEvent | None) -> None:
    if proposal and proposals.validate_linked(session, proposal):
        return
    view = operation.proposal_view(session, proposal) if proposal else {}
    sources = view.get("fontes", [])
    if not view.get("conferencia_atual") or not sources or any(
        not source["cnpj_evidencia"] or not source["cnpj_evidencia"].get("rotulo")
        or source["cnpj_evidencia"]["cnpj"] != source["fornecedor_cnpj"]
        or (view["relatorio"].get("rodada_id") and not source["cnpj_evidencia"].get("paginas"))
        for source in sources
    ):
        raise Conflict("Gere uma nova proposta para conferir o CNPJ do emissor e o saldo antes de continuar.")


def approval_evidence(payload: ActionInput, *, has_pending: bool) -> dict[str, Any]:
    if not payload.aprovador or not payload.nota or not payload.condicoes_aprovadas or not payload.condicoes_conferidas:
        raise ValueError("Registre o aprovador, a origem da aprovação e as condições comerciais conferidas.")
    if has_pending and not payload.ciente_das_pendencias:
        raise ValueError("Confirme que os itens pendentes ficam fora da aprovação.")
    return {
        "aprovador": payload.aprovador,
        "condicoes_aprovadas": payload.condicoes_aprovadas,
        "condicoes_conferidas": payload.condicoes_conferidas,
        "ciente_das_pendencias": payload.ciente_das_pendencias,
    }
