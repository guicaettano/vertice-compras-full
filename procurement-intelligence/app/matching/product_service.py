"""Persistência, recuperação indexada e revisão de pares do catálogo."""
import logging
import re
from collections.abc import Sequence

from sqlalchemy import case, func, or_, select
from sqlalchemy.orm import Session, aliased

from app.config import Settings
from app.matching.embedding_matcher import EmbeddingMatcher
from app.matching.ml_matcher import MLMatcher
from app.matching.product_engine import assess_product
from app.matching.product_evaluation import evaluate
from app.matching.product_normalization import applications_from_text, normalize_product
from app.matching.product_schemas import (
    Decision, MatchAssessment, MatchType, ProductInput, ProductMatchRecord, ProductMetrics, ProductRecord, ProductReview,
    SearchCandidate,
)
from app.models.entities import Product, ProductMatch, ProductSearchKey, Quote, QuoteItem, Supplier
from app.normalization.text_normalizer import normalize
from app.storage.repositories import Conflict, audit, item_data, require

logger = logging.getLogger(__name__)
POSITIVE_TYPES = {MatchType.EXACT_MATCH, MatchType.EQUIVALENT}
REVIEW_DECISIONS = {
    MatchType.EXACT_MATCH: Decision.HUMAN_CONFIRMED, MatchType.EQUIVALENT: Decision.HUMAN_CONFIRMED,
    MatchType.SIMILAR: Decision.HUMAN_SIMILAR, MatchType.NOT_MATCH: Decision.HUMAN_REJECTED,
}


def product_input(row: Product) -> ProductInput:
    return ProductInput.model_validate(row, from_attributes=True)


def product_record(row: Product) -> ProductRecord:
    return ProductRecord.model_validate(row, from_attributes=True)


def register(session: Session, data: ProductInput, settings: Settings) -> ProductRecord:
    require(session, Supplier, data.supplier_id)
    row = session.scalar(select(Product).where(Product.supplier_id == data.supplier_id, Product.supplier_sku == data.supplier_sku))
    if row is not None:
        if product_input(row).model_dump(mode="json") != data.model_dump(mode="json"):
            raise Conflict("Este SKU já está cadastrado neste fornecedor com outros dados.")
        return product_record(row)
    normalized = normalize_product(data, settings.product_attribute_synonyms)
    row = Product(**data.model_dump(mode="json", exclude={"units_per_package"}),
                  units_per_package=data.units_per_package, normalized_description=normalized.item.descricao_normalizada)
    session.add(row)
    session.flush()
    session.add_all(ProductSearchKey(key=key, product_id=row.id) for key in normalized.search_keys())
    return product_record(row)


def import_quote_item(session: Session, identifier: str, settings: Settings) -> ProductRecord:
    row = require(session, QuoteItem, identifier)
    quote = require(session, Quote, row.cotacao_id)
    if not quote.fornecedor_id:
        raise Conflict("A cotação precisa ter um fornecedor identificado.")
    item = item_data(row)
    raw = item.original
    ean = item.ean_gtin if re.fullmatch(r"(?:[0-9]{8}|[0-9]{12,14})", item.ean_gtin or "") else None
    return register(session, ProductInput(
        supplier_id=quote.fornecedor_id, supplier_sku=raw.codigo or f"PDF-{row.id}",
        manufacturer=raw.marca or item.marca, manufacturer_code=raw.referencia or item.referencia, ean=ean,
        description=raw.descricao, category=raw.categoria, vehicle_compatibility=applications_from_text(raw.aplicacao or ""),
        unit=item.unidade_padronizada or raw.unidade, packaging=item.embalagem or raw.embalagem,
        units_per_package=item.quantidade_por_embalagem or None, technical_attributes=item.especificacoes,
    ), settings)


def candidate_products(session: Session, source: Product, limit: int, settings: Settings) -> Sequence[Product]:
    """Usa o índice invertido e materializa somente uma janela de candidatos."""
    keys = normalize_product(product_input(source), settings.product_attribute_synonyms).search_keys()
    if not keys:
        return []
    rank = func.sum(case(keys, value=ProductSearchKey.key, else_=0)).label("rank")
    ranked = (
        select(ProductSearchKey.product_id, rank)
        .join(Product, Product.id == ProductSearchKey.product_id)
        .where(ProductSearchKey.key.in_(keys), Product.supplier_id != source.supplier_id)
        .group_by(ProductSearchKey.product_id)
        .order_by(rank.desc(), ProductSearchKey.product_id)
        .limit(4 * limit)
        .subquery()
    )
    return session.scalars(select(Product).join(ranked, ranked.c.product_id == Product.id)
                           .order_by(ranked.c.rank.desc(), Product.id)).all()


def assess_against(source: Product, candidates: Sequence[Product], settings: Settings) -> list[MatchAssessment]:
    if not candidates:
        return []
    left = normalize_product(product_input(source), settings.product_attribute_synonyms)
    others = [normalize_product(product_input(row), settings.product_attribute_synonyms) for row in candidates]
    embedder = EmbeddingMatcher(settings)
    try:
        vectors = embedder.encode([left.item.descricao_normalizada, *(row.item.descricao_normalizada for row in others)])
    except Exception as exc:
        logger.warning("Embeddings de produtos indisponíveis: %s", type(exc).__name__)
        vectors = {}
    try:
        model = MLMatcher(settings) if vectors or not settings.embeddings else None
    except (ValueError, OSError, RuntimeError) as exc:
        logger.warning("Classificador de produtos indisponível: %s", type(exc).__name__)
        model = None
    return [
        assess_product(left, right, settings.product_match_policy,
                       embedder.similarity(vectors.get(left.item.descricao_normalizada),
                                           vectors.get(right.item.descricao_normalizada)), model)
        for right in others
    ]


def match_record(row: ProductMatch) -> ProductMatchRecord:
    assessment = MatchAssessment.model_validate(row.assessment)
    review = ProductReview.model_validate(row.review) if row.review else None
    if review:
        assessment = assessment.model_copy(update={
            "match_type": review.match_type, "decision": REVIEW_DECISIONS[review.match_type],
        })
    return ProductMatchRecord(
        id=row.id, product_a_id=row.product_a_id, product_b_id=row.product_b_id,
        created_at=row.created_at, review=review, **assessment.model_dump(),
    )


def find_pair(session: Session, a: str, b: str) -> ProductMatch | None:
    return session.scalar(select(ProductMatch).where(ProductMatch.product_a_id == a, ProductMatch.product_b_id == b))


def search_products(session: Session, source: Product, limit: int, settings: Settings) -> list[SearchCandidate]:
    indexed = {row.id: row for row in candidate_products(session, source, limit, settings)}
    other_id = case((ProductMatch.product_a_id == source.id, ProductMatch.product_b_id), else_=ProductMatch.product_a_id)
    related = select(ProductMatch, Product).join(Product, Product.id == other_id).where(
        or_(ProductMatch.product_a_id == source.id, ProductMatch.product_b_id == source.id),
        Product.supplier_id != source.supplier_id,
        ProductMatch.review.is_not(None),
    )
    confirmed = related.where(ProductMatch.review["match_type"].as_string().in_(POSITIVE_TYPES))
    confirmed = confirmed.order_by(ProductMatch.created_at.desc(), ProductMatch.id).limit(limit)
    reviewed = {product.id: match_record(match) for match, product in session.execute(confirmed)}
    reviewed.update({product.id: match_record(match)
                     for match, product in session.execute(related.where(Product.id.in_(indexed)))})
    results = [SearchCandidate.model_validate({**record.model_dump(), "match_id": record.id}) for record in reviewed.values()]
    pending = [row for key, row in indexed.items() if key not in reviewed]
    for product, assessment in zip(pending, assess_against(source, pending, settings), strict=True):
        results.append(SearchCandidate(product_a_id=source.id, product_b_id=product.id, **assessment.model_dump()))
    priority = {
        Decision.HUMAN_CONFIRMED: 0, Decision.AUTO_APPROVED: 1, Decision.HUMAN_REVIEW: 2,
        Decision.HUMAN_SIMILAR: 3, Decision.NOT_APPROVED: 4, Decision.BLOCKED: 5, Decision.HUMAN_REJECTED: 6,
    }
    return sorted(results, key=lambda result: (priority[result.decision], -result.confidence_score,
                                               result.product_a_id, result.product_b_id))[:limit]


def store_assessment(session: Session, a: str, b: str, assessment: MatchAssessment) -> ProductMatchRecord:
    row = find_pair(session, a, b)
    data = assessment.model_dump(mode="json")
    if row and (row.review or row.assessment == data):
        return match_record(row)
    row = row or ProductMatch(product_a_id=a, product_b_id=b)
    row.assessment = data
    session.add(row)
    session.flush()
    audit(session, "PRODUCT_MATCH_ASSESSED", {"match_id": row.id, "product_a_id": a, "product_b_id": b, **data},
          version=assessment.matching_evidence["classifier_version"])
    return match_record(row)


def review_product_match(session: Session, row: ProductMatch, review: ProductReview) -> ProductMatchRecord:
    assessment = MatchAssessment.model_validate(row.assessment)
    if review.match_type in POSITIVE_TYPES and assessment.conflicts:
        raise Conflict("Resolva os conflitos críticos antes de confirmar este par.")
    if review.match_type == MatchType.EXACT_MATCH and assessment.match_type != MatchType.EXACT_MATCH:
        raise Conflict("Confirme a identidade com EAN ou referência do fabricante antes de marcar como exato.")
    value = review.model_dump(mode="json")
    if row.review != value:
        row.review = value
        products = [product_record(require(session, Product, key)).model_dump(mode="json")
                    for key in (row.product_a_id, row.product_b_id)]
        audit(session, "PRODUCT_MATCH_REVIEWED",
              {"match_id": row.id, "review": value, "products": products, "assessment": row.assessment}, user=review.reviewer)
    return match_record(row)


def catalog_metrics(session: Session) -> ProductMetrics:
    left, right = aliased(Product), aliased(Product)
    pairs = session.execute(
        select(ProductMatch, left.category, right.category)
        .join(left, left.id == ProductMatch.product_a_id).join(right, right.id == ProductMatch.product_b_id)
        .execution_options(yield_per=1000)
    )
    return evaluate(
        (Decision(row.assessment["decision"]),
         MatchType(row.review["match_type"]) if row.review else None,
         " / ".join(sorted({normalize(value) for value in (a, b) if value})) or "sem categoria")
        for row, a, b in pairs
    )
