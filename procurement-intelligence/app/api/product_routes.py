"""API do catálogo de produtos e decisões de matching."""
from typing import Annotated

from fastapi import APIRouter, Depends

from app.api import dependencies
from app.config import Settings
from app.matching.product_schemas import (
    CompareInput, ProductInput, ProductMatchRecord, ProductMetrics, ProductRecord, ProductReview,
    QuoteProductInput, SearchCandidate, SearchInput,
)
from app.matching.product_service import (
    assess_against, catalog_metrics, find_pair, import_quote_item, match_record, register, review_product_match,
    search_products, store_assessment,
)
from app.models.database import Database
from app.models.entities import Product, ProductMatch
from app.storage.repositories import require

router = APIRouter(tags=["Product matching"])
DB = Annotated[Database, Depends(dependencies.database)]
Config = Annotated[Settings, Depends(dependencies.settings)]


@router.post("/products", status_code=201)
def create_product(data: ProductInput | QuoteProductInput, db: DB, settings: Config) -> ProductRecord:
    with db.transaction(write=True) as session:
        if isinstance(data, QuoteProductInput):
            return import_quote_item(session, data.quote_item_id, settings)
        return register(session, data, settings)


@router.post("/matching/search")
def search(data: SearchInput, db: DB, settings: Config) -> list[SearchCandidate]:
    with db.transaction() as session:
        return search_products(session, require(session, Product, data.product_id), data.limit, settings)


@router.post("/matching/compare")
def compare(data: CompareInput, db: DB, settings: Config) -> ProductMatchRecord:
    a, b = sorted((data.product_a_id, data.product_b_id))
    if a == b:
        raise ValueError("Informe dois produtos distintos.")
    with db.transaction() as session:
        saved = find_pair(session, a, b)
        if saved and saved.review:
            return match_record(saved)
        left, right = require(session, Product, a), require(session, Product, b)
        assessment, = assess_against(left, [right], settings)
    with db.transaction(write=True) as session:
        return store_assessment(session, a, b, assessment)


@router.get("/matching/metrics")
def metrics(db: DB) -> ProductMetrics:
    with db.transaction() as session:
        return catalog_metrics(session)


@router.get("/matching/{match_id}")
def get_match(match_id: str, db: DB) -> ProductMatchRecord:
    with db.transaction() as session:
        return match_record(require(session, ProductMatch, match_id))


@router.post("/matching/{match_id}/review")
def review(match_id: str, data: ProductReview, db: DB) -> ProductMatchRecord:
    with db.transaction(write=True) as session:
        return review_product_match(session, require(session, ProductMatch, match_id), data)
