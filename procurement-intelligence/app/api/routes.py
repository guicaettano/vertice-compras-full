"""Rotas de ingestão, catálogo, revisão, treino e relatórios."""
import logging
from pathlib import Path
from typing import Annotated, Any
from uuid import uuid4

from fastapi import APIRouter, Depends, File, HTTPException, Response, UploadFile
from pydantic import WithJsonSchema
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.api import dependencies
from app.catalog.canonical_item_service import catalog_entry, merge, promote
from app.catalog.supplier_service import save_supplier
from app.config import Settings
from app.llm import Assistant, RecommendationNote
from app.matching.matcher_orchestrator import REVIEW
from app.ml.train_model import train
from app.models.database import Database
from app.models.entities import Audit, Batch, Canonical, Correspondence, PriceHistory, Quote, QuoteItem, Supplier
from app.models.schemas import (BatchRecord, CanonicalInput, CanonicalRecord, ManualPairsRequest, MappingInput, MatchRecord,
                                MergeInput, PriceRecord, PurchaseRequest, QuoteItemRecord, QuoteRecord, ReviewInput,
                                SupplierInput, SupplierRecord)
from app.pipeline import extract_quote, match_batch, record_recommendations, remap, result_for
from app.pricing.purchase_draft import draft_purchase
from app.reports.excel_report import excel
from app.reports.manual_pairs import manual_pairs_pdf, resolve_manual_pairs
from app.review.review_service import review
from app.storage.repositories import audit, batch_items, batch_matches, quote_rows, require, serialize

router = APIRouter()
logger = logging.getLogger(__name__)
DB = Annotated[Database, Depends(dependencies.database)]
Config = Annotated[Settings, Depends(dependencies.settings)]
# Swagger UI usa o formato binary para mostrar o seletor de arquivos.
PdfUpload = Annotated[UploadFile, WithJsonSchema(
    {"type": "string", "format": "binary", "contentMediaType": "application/pdf"}
)]


def view_batch(session: Session, batch: Batch) -> dict[str, Any]:
    """Agrupa os documentos e seus estados em uma resposta de lote."""
    return {**serialize(batch), "cotacoes": [serialize(row) for row in quote_rows(session, batch.id)]}


def resolve_batch(session: Session, key: str) -> Batch:
    """Aceita o identificador do lote ou de um documento nele."""
    batch = session.get(Batch, key)
    return batch or require(session, Batch, require(session, Quote, key).lote_id)


@router.post("/fornecedores", status_code=201, response_model=SupplierRecord)
def create_supplier(data: SupplierInput, db: DB) -> dict[str, Any]:
    with db.transaction(write=True) as session:
        return serialize(save_supplier(session, data))


@router.post("/fornecedores/{supplier_id}", response_model=SupplierRecord)
def update_supplier(supplier_id: str, data: SupplierInput, db: DB) -> dict[str, Any]:
    with db.transaction(write=True) as session:
        return serialize(save_supplier(session, data, require(session, Supplier, supplier_id)))


@router.get("/fornecedores", response_model=list[SupplierRecord])
def suppliers(db: DB) -> list[dict[str, Any]]:
    with db.transaction() as session:
        return [serialize(row) for row in session.scalars(select(Supplier).order_by(Supplier.nome))]


@router.post("/cotacoes/upload", status_code=201, response_model=BatchRecord)
def upload(
    db: DB,
    settings: Config,
    arquivos: Annotated[list[PdfUpload], File()],
) -> dict[str, Any]:
    """Salva os PDFs localmente, extrai as linhas e preserva diagnósticos."""
    if not 1 <= len(arquivos) <= 20:
        raise HTTPException(422, "Envie entre um e vinte PDFs")
    raw_dir = settings.data_dir / "raw"
    raw_dir.mkdir(parents=True, exist_ok=True)
    stored: list[Path] = []
    try:
        assistant = Assistant(settings)
        with db.transaction(write=True) as session:
            batch = Batch()
            session.add(batch)
            session.flush()
            for file in arquivos:
                name = Path((file.filename or "").replace(chr(92), "/")).name
                if not name.lower().endswith(".pdf") or len(name) > 255:
                    raise HTTPException(422, "Informe um nome de arquivo PDF válido")
                data = file.file.read(settings.max_pdf_bytes + 1)
                if len(data) > settings.max_pdf_bytes:
                    raise HTTPException(413, "O PDF excede o limite configurado")
                path = raw_dir / (uuid4().hex + ".pdf")
                stored.append(path)
                path.write_bytes(data)
                quote = Quote(lote_id=batch.id, arquivo_pdf=name, arquivo_local=path.name)
                session.add(quote)
                session.flush()
                try:
                    extract_quote(session, quote, path, MappingInput(), assistant)
                except ValueError as exc:
                    quote.status = "FALHA_EXTRACAO"
                    quote.avisos = [str(exc)]
                    audit(session, quote.status, {"cotacao": quote.id, "erro": str(exc)}, batch.id)
            if any(row.status != "EXTRAIDA" for row in quote_rows(session, batch.id)):
                batch.status = "REVISAO_EXTRACAO"
            return view_batch(session, batch)
    except Exception:
        for path in stored:
            path.unlink(missing_ok=True)
        raise


@router.post("/cotacoes/{quote_id}/mapeamento", response_model=QuoteRecord)
def adjust_mapping(quote_id: str, mapping: MappingInput, db: DB, settings: Config) -> dict[str, Any]:
    with db.transaction(write=True) as session:
        quote = require(session, Quote, quote_id)
        remap(session, quote, settings.data_dir / "raw" / quote.arquivo_local, mapping, Assistant(settings))
        return serialize(quote)


@router.post("/cotacoes/{key}/processar", response_model=BatchRecord)
def process(key: str, db: DB, settings: Config) -> dict[str, Any]:
    with db.transaction(write=True) as session:
        batch = resolve_batch(session, key)
        match_batch(session, batch, settings, Assistant(settings))
        return view_batch(session, batch)


@router.get("/cotacoes")
def quotations(db: DB) -> list[dict[str, Any]]:
    """Lista os lotes e seus PDFs para facilitar a retomada no painel."""
    with db.transaction() as session:
        batches = {row.id: dict(serialize(row), arquivos=[]) for row in session.scalars(
            select(Batch).order_by(Batch.criado_em.desc(), Batch.id))}
        for batch_id, filename in session.execute(
            select(Quote.lote_id, Quote.arquivo_pdf).order_by(Quote.arquivo_pdf)
        ):
            batches[batch_id]["arquivos"].append(filename)
        return list(batches.values())


@router.get("/cotacoes/{key}", response_model=BatchRecord)
def quotation(key: str, db: DB) -> dict[str, Any]:
    with db.transaction() as session:
        return view_batch(session, resolve_batch(session, key))


@router.get("/cotacoes/{key}/itens", response_model=list[QuoteItemRecord])
def items(key: str, db: DB) -> list[dict[str, Any]]:
    with db.transaction() as session:
        batch = resolve_batch(session, key)
        rows = batch_items(session, batch.id)
        status = {row["item_id"]: row["status_match"] for row in result_for(session, batch.id)["ofertas"]}
        return [dict(serialize(row), status_matching=status[row.id]) for row in rows]


@router.get("/cotacoes/{key}/correspondencias", response_model=list[MatchRecord])
def matches(key: str, db: DB, pendentes: bool = False) -> list[dict[str, Any]]:
    with db.transaction() as session:
        rows = batch_matches(session, resolve_batch(session, key).id)
        return [serialize(row) for row in rows if not pendentes or row.status == REVIEW]


@router.get("/cotacoes/{key}/resultado")
def result(key: str, db: DB, settings: Config, explicar: bool = False) -> dict[str, Any]:
    with db.transaction() as session:
        output = result_for(session, resolve_batch(session, key).id)
    assistant = Assistant(settings)
    if explicar and assistant.active:
        for recommendation in output["recomendacoes"]:
            if recommendation["status"] != "RECOMENDADO":
                continue
            try:
                note = assistant.ask("Explique a decisão fornecida sem alterar preços, condições ou vencedor.",
                                     {k: v for k, v in recommendation.items() if k != "alternativas"},
                                     RecommendationNote)
                recommendation["explicacao_assistida"] = note.explicacao
            except Exception as exc:
                logger.info("Explicação assistida: %s", type(exc).__name__)
                recommendation["aviso_explicacao"] = "Resposta assistida ausente ou inválida"
    return output


@router.post("/cotacoes/{key}/planejar")
def plan_purchase(key: str, request: PurchaseRequest, db: DB) -> dict[str, Any]:
    """Compara as quantidades necessárias e monta rascunhos por fornecedor."""
    with db.transaction() as session:
        batch = resolve_batch(session, key)
        return draft_purchase(result_for(session, batch.id)["ofertas"], request.itens)


@router.post("/matching/{match_id}/revisar", response_model=MatchRecord)
def review_match(match_id: str, data: ReviewInput, db: DB, settings: Config) -> dict[str, Any]:
    with db.transaction(write=True) as session:
        match = require(session, Correspondence, match_id)
        before = match.status
        review(session, match, data)
        if before != match.status:
            if data.apresentacao_confirmada:
                match_batch(session, require(session, Batch, match.lote_id), settings, Assistant(settings),
                            changed_items=frozenset((match.item_a_id, match.item_b_id)))
            else:
                record_recommendations(session, match.lote_id, data.revisado_por, match.dados.get("versao_modelo"))
        return serialize(match)


@router.post("/itens-canonicos", status_code=201, response_model=CanonicalRecord)
def create_canonical(data: CanonicalInput, db: DB) -> dict[str, Any]:
    with db.transaction(write=True) as session:
        row = promote(session, require(session, QuoteItem, data.item_id), data.nome, data.usuario)
        return catalog_entry(session, row)


@router.get("/itens-canonicos", response_model=list[CanonicalRecord])
def catalog(db: DB) -> list[dict[str, Any]]:
    with db.transaction() as session:
        return [catalog_entry(session, row) for row in session.scalars(
            select(Canonical).order_by(Canonical.nome_padronizado))]


@router.get("/itens-canonicos/{key}/historico", response_model=list[PriceRecord])
def price_history(key: str, db: DB) -> list[PriceRecord]:
    """Lista os preços observados com suas condições e a oferta de origem."""
    with db.transaction() as session:
        require(session, Canonical, key)
        prices = session.scalars(select(PriceHistory).where(PriceHistory.item_canonico_id == key)
                                 .order_by(PriceHistory.fornecedor_id, PriceHistory.item_origem_id))
        return [PriceRecord.model_validate(row, from_attributes=True) for row in prices]


@router.post("/itens-canonicos/{target}/fundir", response_model=CanonicalRecord)
def merge_items(target: str, data: MergeInput, db: DB) -> dict[str, Any]:
    with db.transaction(write=True) as session:
        row = merge(session, target, data.origem_id, data.usuario, data.justificativa)
        return catalog_entry(session, row)


@router.post("/ml/treinar")
def train_model(db: DB, settings: Config) -> dict[str, Any]:
    return train(db, settings)


@router.post("/relatorios/{key}/pares-manuais/pdf")
def manual_pair_report(key: str, data: ManualPairsRequest, db: DB) -> Response:
    """Exporta as relações indicadas pelo comprador para conferência."""
    with db.transaction() as session:
        batch = resolve_batch(session, key)
        pairs = resolve_manual_pairs(result_for(session, batch.id)["ofertas"], data.pares)
        batch_id = batch.id
    return Response(manual_pairs_pdf(batch_id, pairs), media_type="application/pdf",
                    headers={"Content-Disposition": f'attachment; filename="pares-manuais-{batch_id}.pdf"'})


@router.get("/relatorios/{key}/excel")
def report(key: str, db: DB) -> Response:
    with db.transaction() as session:
        batch = resolve_batch(session, key)
        pending = [row for row in batch_matches(session, batch.id) if row.status == REVIEW]
        audit_rows = list(session.scalars(select(Audit).where(Audit.lote_id == batch.id).order_by(Audit.data, Audit.id)))
        content = excel(result_for(session, batch.id), pending, audit_rows)
        return Response(content, media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                        headers={"Content-Disposition": f'attachment; filename="cotacao-{batch.id}.xlsx"'})

