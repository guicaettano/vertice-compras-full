"""Orquestra os serviços de extração, normalização, matching e auditoria."""
import logging
from collections import defaultdict
from pathlib import Path
from typing import Any

from fastapi.encoders import jsonable_encoder
from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from app.catalog.canonical_item_service import link
from app.catalog.supplier_service import identify_supplier
from app.config import Settings
from app.ingestion.pdf_extractor import Extracted, extract
from app.llm import Assistant, PairOpinion, SuggestedRows
from app.matching.application_matcher import application_alternatives
from app.matching.candidate_generator import candidates
from app.matching.embedding_matcher import EmbeddingMatcher
from app.matching.matcher_orchestrator import AUTO, NONE, REVIEW, RULES_VERSION, assess
from app.matching.ml_matcher import MLMatcher
from app.matching.rule_matcher import compatibility
from app.models.entities import Batch, Canonical, Correspondence, Quote, QuoteItem, Supplier
from app.models.schemas import MappingInput, Terms
from app.normalization.attribute_extractor import extract_attributes
from app.normalization.text_normalizer import identity, normalize
from app.pricing.price_comparator import as_offer, compare
from app.storage.repositories import (Conflict, audit, batch_items, batch_matches, item_data,
                                      quote_rows, require)

logger = logging.getLogger(__name__)


def apply_extraction(session: Session, quote: Quote, extracted: Extracted, mapping: MappingInput) -> None:
    """Persiste a extração e normalização, inclusive quando faltam dados."""
    supplier = (require(session, Supplier, mapping.fornecedor_id) if mapping.fornecedor_id
                else identify_supplier(session, extracted.termos.fornecedor, extracted.termos.cnpj_fornecedor))
    quote.fornecedor_id = supplier.id if supplier else None
    quote.termos = extracted.termos.model_dump(mode="json")
    quote.texto_bruto = extracted.paginas
    quote.mapeamento = mapping.model_dump(mode="json", exclude_unset=True)
    warnings = list(extracted.avisos)
    if not supplier:
        warnings.append("Fornecedor ausente no cabeçalho")
    quote.avisos = warnings
    quote.status = "EXTRAIDA" if extracted.itens and supplier else "REVISAO_EXTRACAO"
    found = {f"{row.page}:{row.row}" for row in extracted.itens}
    unknown = mapping.correcoes.keys() - found
    if unknown:
        raise ValueError("Linhas de correção inexistentes: " + ", ".join(sorted(unknown)))
    for raw in extracted.itens:
        correction = mapping.correcoes.get(f"{raw.page}:{raw.row}")
        corrected = raw.model_copy(update=correction.model_dump(exclude_unset=True)) if correction else raw
        item = extract_attributes(corrected)
        item.original = raw
        session.add(QuoteItem(cotacao_id=quote.id, pagina=raw.page, linha=raw.row,
                              dados=item.model_dump(mode="json")))
    audit(session, quote.status, {"cotacao": quote.id, "perfil": extracted.perfil,
                                 "itens": len(extracted.itens), "avisos": warnings,
                                 "correcoes": mapping.model_dump(mode="json")["correcoes"]}, quote.lote_id)
    logger.info("Cotação %s: %s linhas (%s)", quote.id, len(extracted.itens), quote.status)


def extract_quote(session: Session, quote: Quote, path: Path, mapping: MappingInput,
                  assistant: Assistant) -> None:
    """Tenta extração estruturada e registra sugestões assistidas como pendências."""
    extracted = extract(path, mapping)
    if not extracted.itens and assistant.active and not mapping.colunas:
        try:
            suggestion = assistant.ask(
                "Sugira linhas de item para revisão. Preserve páginas e descrições originais.",
                [page[:8000] for page in extracted.paginas[:8]], SuggestedRows)
            audit(session, "SUGESTAO_EXTRACAO_LLM",
                  {"cotacao": quote.id, "sugestao": suggestion.model_dump(mode="json")}, quote.lote_id)
            extracted.avisos.append("Sugestão de extração disponível na auditoria. Confirme pelo mapeamento.")
        except Exception as exc:
            logger.info("Extração assistida %s: %s", quote.id, type(exc).__name__)
            extracted.avisos.append("Falha na extração assistida. Confira o mapeamento.")
    apply_extraction(session, quote, extracted, mapping)


def remap(session: Session, quote: Quote, path: Path, mapping: MappingInput, assistant: Assistant) -> None:
    """Substitui uma extração sem invalidar decisões de catálogo existentes."""
    old = list(session.scalars(select(QuoteItem).where(QuoteItem.cotacao_id == quote.id)))
    ids = [item.id for item in old]
    edges = list(session.scalars(select(Correspondence).where(
        or_(Correspondence.item_a_id.in_(ids), Correspondence.item_b_id.in_(ids)))))
    if any(row.item_canonico_id for row in old) or any(edge.decisao_humana for edge in edges):
        raise Conflict("O documento já alimentou o catálogo ou recebeu revisão humana")
    for edge in edges:
        session.delete(edge)
    session.flush()
    for item in old:
        session.delete(item)
    session.flush()
    extract_quote(session, quote, path, mapping, assistant)
    require(session, Batch, quote.lote_id).status = "RECEBIDA"


def match_batch(session: Session, batch: Batch, settings: Settings, assistant: Assistant,
                changed_items: frozenset[str] = frozenset()) -> None:
    """Compara o lote com seus fornecedores e com identidades históricas."""
    current = batch_items(session, batch.id)
    current_ids = {row.id for row in current}
    historic = list(session.scalars(select(QuoteItem).join(Quote).where(
        Quote.lote_id != batch.id, QuoteItem.item_canonico_id.is_not(None))))
    rows = {row.id: row for row in current + historic}
    quotes = {row.cotacao_id: require(session, Quote, row.cotacao_id) for row in rows.values()}
    data = {row.id: item_data(row) for row in rows.values()}
    supplier_ids = {row.id: quotes[row.cotacao_id].fornecedor_id for row in rows.values()}
    offers = [(row.id, supplier, data[row.id]) for row in current if (supplier := supplier_ids[row.id])]
    pair_ids = set(candidates(offers, settings.cutoff, settings.top_n))
    alias_index: dict[tuple[str, str], list[str]] = defaultdict(list)
    for row in historic:
        supplier = supplier_ids[row.id]
        code = identity(data[row.id].original.codigo)
        if supplier and code:
            alias_index[(supplier, code)].append(row.id)
    prior_offers = [(row.id, supplier, data[row.id]) for row in historic
                    if (supplier := supplier_ids[row.id])]
    # Pesquisa histórica por lote sem cruzar ou reprocessar pares de cotações antigas.
    if offers and prior_offers:
        historical_candidates = candidates(
            [(offer_id, "lote", item) for offer_id, _, item in offers] +
            [(offer_id, "catalogo", item) for offer_id, _, item in prior_offers],
            settings.cutoff, settings.top_n)
        pair_ids.update(pair for pair in historical_candidates if supplier_ids[pair[0]] != supplier_ids[pair[1]])
    alias_pairs = set()
    for offer_id, supplier, item in offers:
        code = identity(item.original.codigo)
        if code:
            alias_pairs.update(tuple(sorted((offer_id, old))) for old in alias_index.get((supplier, code), []))
    pair_ids.update(alias_pairs)
    embedder = EmbeddingMatcher(settings)
    model = MLMatcher(settings)
    existing = {(row.item_a_id, row.item_b_id): row for row in batch_matches(session, batch.id)}
    fresh = sorted(pair for pair in pair_ids if pair not in existing or (
        existing[pair].status in {REVIEW, NONE} and
        (existing[pair].dados.get("versao_modelo") != model.version
         or existing[pair].dados.get("versao_regras") != RULES_VERSION
         or changed_items.intersection(pair))))
    try:
        vectors = embedder.encode([data[key].descricao_normalizada for pair in fresh for key in pair])
        active_model: MLMatcher | None = model
    except Exception as exc:
        logger.info("Embeddings indisponíveis no lote %s: %s", batch.id, type(exc).__name__)
        audit(session, "EMBEDDINGS_INDISPONIVEIS", {"erro": type(exc).__name__}, batch.id)
        vectors = {}
        active_model = None
    assessed = []
    for left, right in fresh:
        a, b = data[left], data[right]
        result = assess(a, b, embedder.similarity(vectors.get(a.descricao_normalizada),
                                                   vectors.get(b.descricao_normalizada)),
                        active_model, alias=(left, right) in alias_pairs)
        assessed.append((left, right, result))
    # Vínculos mais fortes entram primeiro. A compatibilidade é conferida no grupo inteiro.
    assessed.sort(key=lambda row: (-float(row[2]["score"]), row[0], row[1]))
    for left, right, result in assessed:
        canonical = None
        if result["status"] == AUTO:
            try:
                canonical = link(session, rows[left], rows[right])
            except Conflict as exc:
                result.update(status=REVIEW, justificativa=str(exc))
        if result["status"] == REVIEW and assistant.active:
            try:
                opinion = assistant.ask(
                    "Avalie a equivalência e sugira categoria se houver evidência. Seu parecer é consultivo.",
                    result["evidencias"], PairOpinion)
                result["evidencias"]["opiniao_llm"] = opinion.model_dump(mode="json")
            except Exception as exc:
                logger.info("Parecer assistido %s/%s: %s", left, right, type(exc).__name__)
                result["evidencias"]["falha_llm"] = "Resposta ausente ou inválida"
        match = existing.get((left, right)) or Correspondence(lote_id=batch.id, item_a_id=left, item_b_id=right)
        match.item_canonico_id = canonical
        match.status = result["status"]
        match.dados = jsonable_encoder(result)
        session.add(match)
        session.flush()
        audit(session, match.status, {"correspondencia": match.id, "itens": [left, right],
                                      "score": result["score"], "justificativa": result["justificativa"],
                                      "divergencias": result["evidencias"]["divergencias"]}, batch.id,
              version=active_model.version if active_model else None)
    batch.status = "PROCESSADA" if all(quote.status == "EXTRAIDA" for quote in quote_rows(session, batch.id)) else "REVISAO_EXTRACAO"
    version = active_model.version if active_model else None
    recommendations = record_recommendations(session, batch.id, version=version)
    audit(session, "PROCESSAMENTO_CONCLUIDO", {"itens_lote": len(current_ids),
                                             "novos_pares": len(fresh), "status": batch.status,
                                             "recomendacoes": recommendations},
          batch.id, version=version)


def result_for(session: Session, batch_id: str) -> dict[str, Any]:
    """Recalcula recomendações com as revisões e fusões mais recentes."""
    items = batch_items(session, batch_id)
    matches = batch_matches(session, batch_id)
    reviewed: dict[str, list[Correspondence]] = defaultdict(list)
    for match in matches:
        reviewed[match.item_a_id].append(match)
        reviewed[match.item_b_id].append(match)
    groups: dict[str, list[dict[str, Any]]] = defaultdict(list)
    unmatched = []
    all_offers = []
    for item in items:
        source = require(session, Quote, item.cotacao_id)
        supplier = require(session, Supplier, source.fornecedor_id) if source.fornecedor_id else None
        offer = as_offer(item.id, supplier.id if supplier and supplier.ativo else None,
                         supplier.nome if supplier else None, item_data(item), Terms.model_validate(source.termos))
        relevant = sorted(reviewed[item.id], key=lambda pair: (
            pair.status not in {AUTO, "APROVADO"}, pair.status != REVIEW, -pair.dados["score"]))
        match = relevant[0] if relevant else None
        offer.update(item_canonico=item.item_canonico_id, arquivo_pdf=source.arquivo_pdf, cotacao_id=source.id,
                     score_match=match.dados["score"] if match else None,
                     probabilidade_match=match.dados["probabilidade_modelo"] if match else None,
                     status_match=match.status if match else NONE,
                     justificativa=match.dados["justificativa"] if match else "Sem candidato no limiar configurado")
        all_offers.append(offer)
        if item.item_canonico_id:
            groups[item.item_canonico_id].append(offer)
        else:
            unmatched.append(item.id)
    recommendations = []
    for key, offers in groups.items():
        canonical = require(session, Canonical, key)
        recommendations.append({"item_canonico": key, "descricao_padronizada": canonical.descricao_padronizada,
                                **compare(offers), "alternativas": offers})
    extraction_pending = [{"cotacao_id": quote.id, "arquivo_pdf": quote.arquivo_pdf, "avisos": quote.avisos}
                          for quote in quote_rows(session, batch_id) if quote.avisos]
    return {"lote_id": batch_id, "recomendacoes": recommendations, "ofertas": all_offers,
            "alternativas_aplicacao": application_alternatives(all_offers),
            "itens_sem_vinculo": unmatched, "pendencias_extracao": extraction_pending,
            "pendencias_matching": [match.id for match in matches if match.status == REVIEW]}


def record_recommendations(session: Session, batch_id: str, user: str | None = None,
                           version: str | None = None) -> int:
    """Persiste o resultado de preço após processamento ou alteração humana."""
    count = 0
    for recommendation in result_for(session, batch_id)["recomendacoes"]:
        if recommendation["status"] != "RECOMENDADO":
            continue
        count += 1
        decision = {key: value for key, value in recommendation.items() if key != "alternativas"}
        decision["alternativas"] = [
            {key: offer[key] for key in ("item_id", "fornecedor", "preco_unitario",
                                        "custo_unitario_completo", "status_match")}
            for offer in recommendation["alternativas"]
        ]
        audit(session, "FORNECEDOR_RECOMENDADO", decision, batch_id, user, version)
    return count

