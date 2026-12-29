"""API local da compra estruturada. Apenas os eventos de reposição podem aprovar."""
from io import BytesIO
from datetime import datetime
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Annotated, Literal
from urllib.parse import quote
from uuid import UUID
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Depends, File, Form, Header, HTTPException, Query, Request, Response, UploadFile
from sqlalchemy import select

from app import replenishment as operation
from app.api.demand_service import local_or_demand_service
from app.api.agent_routes import _provider_status
from app.api.quick_purchase_routes import Config, read_pdf, read_quotes
from app.api.replenishment_routes import DB, Name, Note, pdf_download
from app.api.stock_replenishment_routes import MAX_COMPARISON_BYTES, MAX_FILE_BYTES, erp_store_status, read_upload
from app.application import daily_lists, demand, demand_jobs, exports, presentation, reviews
from app.application.demand_commands import run_analysis
from app.catalog.sales_erp import MAX_PAGE, list_sales
from app.catalog.stock_erp import ERPUnavailable, MAX_STOCK_VIEW_PAGE, STORES, list_stock
from app.ingestion.pdf_extractor import Extracted, extract
from app.models.schemas import Terms as DocumentTerms
from app.normalization.text_normalizer import normalize
from app.policies.service import get_active_policy
from app.pricing.direct_comparison import compare_documents
from app.models.entities import CycleExport, CycleRevision, CycleSource, PurchaseCycle, ReplenishmentEvent, now
from app.storage.repositories import Conflict, Missing
from app.workflows import proposals, purchase_cycle as flow, sourcing

router = APIRouter(prefix="/api/compras/v1", tags=["Ciclos de compra"], dependencies=[Depends(local_or_demand_service)])
IdempotencyKey = Annotated[str, Header(min_length=1, max_length=200)]


class Reprocess(flow.Reason):
    condicoes: sourcing.Terms | None = None


@router.post("/cotacoes/comparar")
def direct_compare(settings: Config, cotacoes: Annotated[list[UploadFile], File()],
                   fornecedores: Annotated[list[str], Form()]):
    names = [name.strip() for name in fornecedores]
    if not 2 <= len(cotacoes) <= 10 or len(names) != len(cotacoes):
        raise ValueError("Envie de 2 a 10 cotações, com um fornecedor por arquivo.")
    normalized = {normalize(name) for name in names}
    if "" in normalized or len(normalized) != len(names) or any(len(name) > 150 for name in names):
        raise ValueError("Informe um nome distinto de até 150 caracteres para cada fornecedor.")
    documents = []
    remaining = MAX_COMPARISON_BYTES
    with TemporaryDirectory(prefix="comparacao-cotacoes-") as folder:
        pdf_path = Path(folder) / "cotacao.pdf"
        for name, upload in zip(names, cotacoes, strict=True):
            is_pdf = (upload.filename or "").lower().endswith(".pdf")
            limit = min(remaining, MAX_FILE_BYTES)
            filename, content = (read_pdf(upload, min(settings.max_pdf_bytes, limit)) if is_pdf
                                 else read_upload(upload, limit))
            if not content:
                raise ValueError(f"{filename}: o arquivo está vazio.")
            remaining -= len(content)
            source = content
            if is_pdf:
                pdf_path.write_bytes(content)
                try:
                    source = extract(pdf_path)
                except ValueError as error:
                    source = Extracted(termos=DocumentTerms(), itens=[], paginas=[], avisos=[str(error)])
            documents.append((name, filename, source))
    return compare_documents(documents, datetime.now(ZoneInfo("America/Bahia")).date())


@router.get("/lojas")
def stores():
    return {"lojas": [{"id": store.alias, "nome": store.name, "provider": store.provider} for store in STORES.values()]}


@router.get("/vendas")
def sales(settings: Config, response: Response, loja_id: flow.Store,
          mes: Annotated[str, Query(pattern=r"^[0-9]{4}-[0-9]{2}$")],
          pagina: Annotated[int, Query(ge=1, le=MAX_PAGE)] = 1,
          visao: Literal["itens", "vendas"] = "itens"):
    response.headers["Cache-Control"] = "private, no-store"
    try:
        return list_sales(settings, STORES[loja_id], mes, pagina, grouped=visao == "vendas")
    except ERPUnavailable as error:
        raise HTTPException(503, str(error)) from None


@router.get("/estoque")
def stock(settings: Config, response: Response, loja_id: flow.Store,
          pagina: Annotated[int, Query(ge=1, le=MAX_STOCK_VIEW_PAGE)] = 1):
    response.headers["Cache-Control"] = "private, no-store"
    try:
        return list_stock(settings.erp_source_env_file, STORES[loja_id], pagina)
    except ERPUnavailable as error:
        raise HTTPException(503, str(error)) from None


@router.get("/configuracoes")
def configurations(request: Request, db: DB, settings: Config, response: Response, loja_id: flow.Store | None = None):
    stock = erp_store_status(settings, response, getattr(request.state, "demand_service_store", None))
    with db.transaction() as session:
        policy = get_active_policy(session, loja_id) if loja_id else None
    return {**stock, **presentation.visible_agents(_provider_status(settings)), "politica": policy}


@router.post("/ciclos/analisar", status_code=201)
def analyze(request: Request, response: Response, payload: demand.AnalyzeDemandInput, db: DB,
            settings: Config, idempotency_key: IdempotencyKey):
    store = getattr(request.state, "demand_service_store", None)
    if store is not None:
        if store != payload.loja_id or request.state.demand_service_actor != payload.autor:
            raise HTTPException(403, "Serviço sem autorização para a loja ou operador.")
        if payload.modo not in demand.MANAGED_ERP_MODES or payload.demonstracao or payload.linhas:
            raise HTTPException(422, "Use uma análise de demanda baseada no ERP.")
        response.status_code = 202
        return demand_jobs.submit(db, payload, idempotency_key)
    try:
        return run_analysis(payload, db, settings, idempotency_key, clock=now)
    except ERPUnavailable as error:
        raise HTTPException(503, str(error)) from None


@router.get("/ciclos/analises/atual")
def latest_analysis(request: Request, db: DB, loja_id: flow.Store):
    actor = getattr(request.state, "demand_service_actor", None)
    if actor is None:
        raise HTTPException(404, "Operação indisponível.")
    return demand_jobs.latest(db, loja_id, actor)


@router.get("/ciclos/analises/{job_id}")
def analysis_status(request: Request, job_id: UUID, db: DB, loja_id: flow.Store, pagina: int = Query(1, ge=1)):
    actor = getattr(request.state, "demand_service_actor", None)
    if actor is None:
        raise HTTPException(404, "Operação indisponível.")
    return demand_jobs.status(db, job_id.hex, loja_id, actor, pagina)


@router.post("/ciclos/importar", status_code=201)
def import_list(db: DB, arquivo: Annotated[UploadFile, File()], loja_id: Annotated[flow.Store, Form()],
                autor: Annotated[Name, Form()], idempotency_key: IdempotencyKey):
    filename, content = read_upload(arquivo, MAX_FILE_BYTES)
    with db.transaction(write=True) as session:
        return demand.import_purchase_list(session, loja_id, autor, filename, content, idempotency_key)


@router.get("/ciclos/{cycle_id}/arquivos/{kind}")
def list_spreadsheet(cycle_id: UUID, kind: Literal["cotacao", "modelo", "interna", "pedido"], db: DB):
    with db.transaction() as session:
        cycle = flow.get_cycle(session, cycle_id.hex)
        state = presentation.enrich_cycle(session, cycle) if kind == "interna" else flow.quotation_list_state(session, cycle)
        if kind == "pedido":
            data = exports.export_order_pdf(state, store=STORES[cycle.loja_id].name,
                                            cycle_id=cycle.id, version=cycle.versao)
            return pdf_download(data, f"pedido-{cycle.id}-{cycle.versao}.pdf")
        data = exports.export_list_xlsx(state, kind)
        return Response(data, media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet", headers={
            "Content-Disposition": f'attachment; filename="lista-{cycle.id}-{cycle.versao}-{kind}.xlsx"',
            "Cache-Control": "no-store", "X-Content-Type-Options": "nosniff",
        })


@router.post("/ciclos", status_code=201)
def create(payload: flow.CycleInput, db: DB,
           idempotency_key: Annotated[str, Header(min_length=1, max_length=200)]):
    with db.transaction(write=True) as session:
        return presentation.enrich_cycle(session, flow.create_cycle(session, payload, idempotency_key))


def cycles(session, store=None):
    query = select(PurchaseCycle).order_by(PurchaseCycle.criado_em.desc(), PurchaseCycle.id)
    return session.scalars(query.where(PurchaseCycle.loja_id == store) if store else query)


@router.get("/ciclos")
def list_cycles(db: DB, loja_id: flow.Store | None = None):
    with db.transaction() as session:
        return [presentation.enrich_cycle(session, item) for item in cycles(session, loja_id)]


@router.get("/ciclos/lista-ativa")
def active_list(db: DB, loja_id: flow.Store):
    with db.transaction() as session:
        return daily_lists.active(session, loja_id)


@router.get("/ciclos/{cycle_id}")
def read(cycle_id: UUID, db: DB):
    with db.transaction() as session:
        return presentation.enrich_cycle(session, flow.get_cycle(session, cycle_id.hex))


@router.get("/ciclos/{cycle_id}/linhas")
def lines(cycle_id: UUID, db: DB, cursor: int = Query(0, ge=0), limite: int = Query(100, ge=1, le=500),
          versao: int | None = None, busca: str = ""):
    with db.transaction() as session:
        cycle = flow.get_cycle(session, cycle_id.hex)
        if versao is not None and versao != cycle.versao or cursor and versao is None:
            raise Conflict(f"Recarregue a lista na versão {cycle.versao}.")
        items = [row for row in flow.current(session, cycle)["linhas"]
                 if busca.casefold() in (row["sku"] + " " + row["descricao"]).casefold()]
        items.sort(key=lambda row: (row["prioridade"], row["sku"]))
        return {"versao": cycle.versao, "linhas": items[cursor:cursor+limite],
                "cursor": cursor + limite if cursor + limite < len(items) else None}


@router.get("/ciclos/{cycle_id}/historico")
def history(cycle_id: UUID, db: DB):
    with db.transaction() as session:
        cycle = flow.get_cycle(session, cycle_id.hex)
        revisions = session.scalars(select(CycleRevision).where(CycleRevision.ciclo_id == cycle.id)
                                    .order_by(CycleRevision.versao))
        return [{"versao": rev.versao, "autor": rev.autor, "motivo": rev.motivo,
                 "etapa": rev.etapa, "criado_em": operation.iso(rev.criado_em),
                 "estado": rev.estado} for rev in revisions]


@router.get("/ciclos/{cycle_id}/fontes/{source_id}")
def source(cycle_id: UUID, source_id: UUID, db: DB):
    with db.transaction() as session:
        cycle = flow.get_cycle(session, cycle_id.hex)
        file = session.get(CycleSource, source_id.hex)
        revisions = session.scalars(select(CycleRevision).where(
            CycleRevision.ciclo_id == cycle.id, CycleRevision.etapa.in_(["receber", "corrigir"])))
        if not file or not any(any(item["id"] == file.id for item in rev.estado["fontes"]) for rev in revisions):
            raise Missing("Documento não localizado neste ciclo.")
        return Response(file.conteudo, media_type="application/octet-stream", headers={
            "Content-Disposition": f"attachment; filename*=UTF-8''{quote(file.arquivo, safe='')}",
            "Cache-Control": "no-store", "X-Content-Type-Options": "nosniff", "ETag": f'"{file.resumo}"',
        })


@router.post("/ciclos/{cycle_id}/fontes/{source_id}/reprocessar")
def reprocess_source(cycle_id: UUID, source_id: UUID, payload: Reprocess, db: DB, settings: Config):
    with db.transaction() as session:
        cycle = flow.get_cycle(session, cycle_id.hex)
        flow.check(session, cycle, payload)
        active = next((row for row in flow.current(session, cycle)["fontes"] if row["id"] == source_id.hex), None)
        if not active:
            raise Missing("Selecione um documento vigente nesta rodada.")
        file = session.get(CycleSource, source_id.hex)
        round_id, cnpj, filename, content, channel = (
            UUID(cycle.rodada_id), file.cnpj, file.arquivo, file.conteudo, file.canal,
        )
        terms = payload.condicoes.model_dump(mode="json", exclude_none=True) if payload.condicoes is not None else active.get("condicoes")
    if channel == "pdf":
        with BytesIO(content) as buffer:
            (document, _), = read_quotes(settings, [UploadFile(buffer, filename=filename)], [cnpj])
        evidence = sourcing.pdf_rows(document, cnpj)
    else:
        evidence = sourcing.table_rows(filename, content, cnpj)
    with db.transaction(write=True) as session:
        cycle = sourcing.receive(session, round_id.hex, payload, cnpj, filename, content, channel, evidence, settings,
                                 terms, reprocess=True)
        return presentation.enrich_cycle(session, cycle)


@router.patch("/ciclos/{cycle_id}/linhas/{sku:path}")
def edit(cycle_id: UUID, sku: str, payload: flow.Change, db: DB):
    with db.transaction(write=True) as session:
        cycle = flow.get_cycle(session, cycle_id.hex)
        if flow.check(session, cycle, payload):
            raise Conflict("A lista está congelada.")
        state = flow.current(session, cycle)
        item = next((row for row in state["linhas"] if row["sku"] == sku), None)
        if not item:
            raise Missing("SKU ausente.")
        changes = payload.model_dump(include={"quantidade", "prioridade", "excluida"}, exclude_none=True)
        if not changes:
            raise ValueError("Informe a quantidade ou prioridade.")
        flow.update_line(item, changes)
        flow.save(session, cycle, state, payload.autor, "ajustar", payload.motivo)
        return presentation.enrich_cycle(session, cycle)


@router.post("/ciclos/{cycle_id}/linhas/ajustar")
def edit_batch(cycle_id: UUID, payload: flow.BatchChange, db: DB):
    with db.transaction(write=True) as session:
        cycle = flow.get_cycle(session, cycle_id.hex)
        if flow.check(session, cycle, payload):
            raise Conflict("A lista está congelada.")
        state = flow.current(session, cycle)
        by_sku = {row["sku"]: row for row in state["linhas"]}
        if len({row.sku for row in payload.linhas}) != len(payload.linhas):
            raise ValueError("Cada SKU pode ser ajustado uma vez por envio.")
        for row in payload.linhas:
            if row.sku not in by_sku:
                raise Missing(f"SKU ausente: {row.sku}.")
            changes = row.model_dump(exclude={"sku"}, exclude_none=True)
            if not changes:
                raise ValueError(f"Informe a quantidade, prioridade ou seleção para {row.sku}.")
            flow.update_line(by_sku[row.sku], changes)
        flow.save(session, cycle, state, payload.autor, "ajustar_lista", payload.motivo)
        return presentation.enrich_cycle(session, cycle)


@router.post("/ciclos/{cycle_id}/linhas")
def include(cycle_id: UUID, payload: flow.Include, db: DB):
    with db.transaction(write=True) as session:
        cycle = flow.get_cycle(session, cycle_id.hex)
        if flow.check(session, cycle, payload):
            raise Conflict("A lista está congelada.")
        state = flow.current(session, cycle)
        if state.get("modo_analise") in {"plano_estoque", "erp_direto", "erp_sincronizado"}:
            raise Conflict("Use uma lista manual independente para peças fora do plano de estoque.")
        if any(row["sku"] == payload.linha.sku for row in state["linhas"]):
            raise Conflict("O SKU já consta da lista.")
        if len(state["linhas"]) >= 20_000:
            raise ValueError("O ciclo já atingiu o limite de 20 mil linhas.")
        if (cycle.leitura["modo"] == "cobertura") != bool(payload.linha.simulacao) and not (
            state.get("modo_analise") == "cobertura" and not payload.linha.simulacao
        ):
            raise ValueError("A linha deve seguir o mesmo modo de cálculo do ciclo.")
        state["linhas"].append(flow.line_state(payload.linha))
        flow.save(session, cycle, state, payload.autor, "incluir", payload.motivo)
        return presentation.enrich_cycle(session, cycle)


def apply_command(db, cycle_id, payload, function):
    with db.transaction(write=True) as session:
        cycle = flow.get_cycle(session, cycle_id.hex)
        function(session, cycle, payload)
        return presentation.enrich_cycle(session, cycle)


@router.post("/ciclos/{cycle_id}/congelar")
def freeze(cycle_id: UUID, payload: flow.Command, db: DB):
    return apply_command(db, cycle_id, payload, flow.freeze)


@router.post("/ciclos/{cycle_id}/revisar")
def revise(cycle_id: UUID, payload: flow.Reason, db: DB):
    return apply_command(db, cycle_id, payload, flow.revise)


@router.post("/ciclos/{cycle_id}/rodadas", status_code=201)
def open_round(cycle_id: UUID, payload: flow.OpenRound, db: DB):
    return apply_command(db, cycle_id, payload, flow.open_round)


@router.post("/ciclos/{cycle_id}/cenarios")
def calculate(cycle_id: UUID, payload: flow.Calculate, db: DB):
    return apply_command(db, cycle_id, payload, proposals.calculate)


@router.post("/ciclos/{cycle_id}/selecionar")
def select_offer(cycle_id: UUID, payload: flow.SelectOffer, db: DB):
    return apply_command(db, cycle_id, payload, proposals.choose_offer)


@router.post("/ciclos/{cycle_id}/propostas")
def propose(cycle_id: UUID, payload: flow.Command, db: DB):
    return apply_command(db, cycle_id, payload, proposals.propose)


def receive(db, round_id, cnpj, filename, content, channel, evidence, settings, version, request_version, author, reason,
            terms=None, reprocess=False):
    command = flow.Calculate(versao_esperada=version, versao_reposicao=request_version, autor=author, motivo=reason)
    with db.transaction(write=True) as session:
        cycle = sourcing.receive(session, round_id.hex, command, cnpj, filename, content, channel, evidence, settings,
                                 sourcing.Terms.model_validate_json(terms).model_dump(mode="json", exclude_none=True)
                                 if terms else None, reprocess)
        return presentation.enrich_cycle(session, cycle)


@router.post("/rodadas/{round_id}/tabelas")
def table(round_id: UUID, db: DB, settings: Config, arquivo: Annotated[UploadFile, File()],
          cnpj: Annotated[str, Form()], versao_esperada: Annotated[int, Form(ge=1)],
          versao_reposicao: Annotated[int, Form(ge=1)], autor: Annotated[Name, Form()],
          motivo: Annotated[Note | None, Form()] = None,
          condicoes: Annotated[str | None, Form(max_length=4000)] = None,
          reprocessar: Annotated[bool, Form()] = False):
    cnpj = operation.supplier_cnpj(cnpj)
    filename, content = read_upload(arquivo, MAX_FILE_BYTES)
    evidence = sourcing.table_rows(filename, content, cnpj)
    return receive(db, round_id, cnpj, filename, content, "tabela", evidence, settings,
                   versao_esperada, versao_reposicao, autor, motivo, condicoes, reprocessar)


@router.post("/rodadas/{round_id}/pdfs")
def pdf(round_id: UUID, db: DB, settings: Config, arquivo: Annotated[UploadFile, File()],
        cnpj: Annotated[str, Form()], versao_esperada: Annotated[int, Form(ge=1)],
        versao_reposicao: Annotated[int, Form(ge=1)], autor: Annotated[Name, Form()],
        motivo: Annotated[Note | None, Form()] = None,
        condicoes: Annotated[str | None, Form(max_length=4000)] = None,
        reprocessar: Annotated[bool, Form()] = False):
    cnpj = operation.supplier_cnpj(cnpj)
    (document, content), = read_quotes(settings, [arquivo], [cnpj])
    evidence = sourcing.pdf_rows(document, cnpj)
    return receive(db, round_id, cnpj, document.filename, content, "pdf", evidence, settings,
                   versao_esperada, versao_reposicao, autor, motivo, condicoes, reprocessar)


@router.get("/decisoes")
def decisions(db: DB, loja_id: flow.Store | None = None, ciclo_id: UUID | None = None, estado: str = "aberta",
              cursor: int = Query(0, ge=0), limite: int = Query(100, ge=1, le=500)):
    with db.transaction() as session:
        result = [{**row, "ciclo_id": cycle.id, "loja_id": cycle.loja_id, "versao": cycle.versao}
                  for cycle in cycles(session, loja_id) if not ciclo_id or cycle.id == ciclo_id.hex
                  for row in flow.current(session, cycle)["decisoes"] if row["estado"] == estado]
        return result[cursor:cursor + limite]


@router.post("/decisoes/{decision_id}/resolver")
def resolve(decision_id: UUID, payload: flow.Resolve, db: DB):
    with db.transaction(write=True) as session:
        for cycle in cycles(session):
            state = flow.current(session, cycle)
            row = next((item for item in state["decisoes"] if item["id"] == decision_id.hex), None)
            if not row:
                continue
            request = flow.check(session, cycle, payload)
            if payload.acao == "revisar":
                reviews.resolve_review(session, cycle, state, row, payload)
            elif payload.acao == "revogar" and row["estado"] in {"recusada", "resolvida"}:
                reviews.revoke_review(session, cycle, state, row, payload)
            elif payload.acao == "recusar" and row["estado"] == "aberta":
                row.update(estado="recusada", responsavel=payload.autor, justificativa=payload.motivo)
            else:
                raise Conflict("A ação não corresponde ao estado da pendência.")
            sourcing.invalidate(session, request, state, payload.autor, payload.motivo)
            flow.save(session, cycle, state, payload.autor, payload.acao, payload.motivo)
            return presentation.enrich_cycle(session, cycle)
        raise Missing("Decisão não localizada na versão ativa.")


@router.get("/propostas/{proposal_id}/arquivos/{destino}")
def download(proposal_id: UUID, destino: str, db: DB):
    with db.transaction(write=True) as session:
        proposal = session.get(ReplenishmentEvent, proposal_id.hex)
        if not proposal or not proposal.proposta:
            raise Missing("Proposta não encontrada.")
        request = operation.get_request(session, proposal.reposicao_id)
        if request.status not in {operation.APROVADA, operation.CONFIRMADA, operation.ENTREGUE} or (
                operation.latest_proposal(session, request) != proposal):
            raise Conflict("A exportação exige uma aprovação vigente.")
        if request.status == operation.APROVADA:
            proposals.validate_linked(session, proposal)
        file = session.get(CycleExport, (proposal.id, destino))
        if not file:
            raise Missing("Arquivo não disponível para este destino.")
        extension, media = {
            "auditoria": ("json", "application/json"),
            "todos": ("zip", "application/zip"),
        }.get(destino, ("xlsx", "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"))
        filename = f"{request.loja}-{proposal.proposta['ciclo_id']}-{proposal.id}-{destino}.{extension}"
        return Response(file.conteudo, media_type=media, headers={
            "Content-Disposition": f'attachment; filename="{filename}"', "Cache-Control": "no-store",
            "X-Content-Type-Options": "nosniff", "ETag": f'"{file.resumo}"',
        })
