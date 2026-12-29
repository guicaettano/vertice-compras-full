"""Identidade mestre, aliases, fusões e histórico de preço."""
from collections import defaultdict
from decimal import Decimal
from itertools import combinations
from typing import Any

from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from app.matching.rule_matcher import compatibility
from app.models.entities import Canonical, Correspondence, PriceHistory, Quote, QuoteItem, now
from app.storage.repositories import Conflict, audit, item_data, require, serialize


def members(session: Session, canonical_id: str) -> list[QuoteItem]:
    """Lista as ofertas que documentam os aliases existentes."""
    return list(session.scalars(select(QuoteItem).where(QuoteItem.item_canonico_id == canonical_id)
                                .order_by(QuoteItem.id)))


def record_price(session: Session, row: QuoteItem) -> None:
    """Grava uma observação por oferta e atualiza a associação em fusões."""
    quote = require(session, Quote, row.cotacao_id)
    data = item_data(row)
    current = session.get(PriceHistory, row.id)
    if not row.item_canonico_id or not quote.fornecedor_id or data.preco_unitario_padronizado is None or not data.unidade_padronizada:
        if current:
            session.delete(current)
        return
    record = current or PriceHistory(item_origem_id=row.id)
    record.item_canonico_id = row.item_canonico_id
    record.fornecedor_id = quote.fornecedor_id
    record.data_cotacao = quote.termos.get("data_cotacao")
    record.preco_unitario = data.preco_unitario_padronizado
    record.unidade = data.unidade_padronizada
    record.moeda = quote.termos.get("moeda")
    record.condicoes_comerciais = quote.termos
    session.add(record)


def promote(session: Session, row: QuoteItem, name: str | None = None,
            user: str | None = None) -> Canonical:
    """Promove a oferta e preserva seu primeiro alias e histórico."""
    if row.item_canonico_id:
        return require(session, Canonical, row.item_canonico_id)
    data = item_data(row)
    canonical = Canonical(nome_padronizado=name or data.descricao_normalizada,
                          descricao_padronizada=data.descricao_normalizada,
                          atributos=data.model_dump(mode="json", include={
                              "marca", "modelo", "categoria", "ean_gtin", "referencia",
                              "codigo_interno", "unidade_padronizada", "embalagem",
                              "quantidade_por_embalagem", "especificacoes"}))
    session.add(canonical)
    session.flush()
    row.item_canonico_id = canonical.id
    record_price(session, row)
    audit(session, "ITEM_CANONICO_CRIADO", {"item": row.id, "item_canonico": canonical.id},
          require(session, Quote, row.cotacao_id).lote_id, user)
    return canonical


def group_conflict(session: Session, left: list[QuoteItem], right: list[QuoteItem],
                   allow_missing: bool) -> str | None:
    """Bloqueia contradições diretas e transitivas com o catálogo e as revisões."""
    a_ids, b_ids = {row.id for row in left}, {row.id for row in right}
    rejected = session.scalar(select(Correspondence.id).where(
        Correspondence.decisao_humana.in_(["rejeitar", "criar_canonico"]),
        or_((Correspondence.item_a_id.in_(a_ids)) & (Correspondence.item_b_id.in_(b_ids)),
            (Correspondence.item_a_id.in_(b_ids)) & (Correspondence.item_b_id.in_(a_ids)))).limit(1))
    if rejected:
        return "Existe uma decisão humana de não equivalência entre os grupos"
    for a in left:
        for b in right:
            if a.id == b.id:
                continue
            differences = compatibility(item_data(a), item_data(b))
            if any(value["tipo"] == "conflito" or not allow_missing for value in differences.values()):
                return "Atributos incompatíveis no grupo: " + ", ".join(differences)
    return None


def link(session: Session, a: QuoteItem, b: QuoteItem, user: str | None = None) -> str:
    """Associa duas ofertas a uma identidade, validando todos os membros."""
    if a.item_canonico_id and a.item_canonico_id == b.item_canonico_id:
        if problem := group_conflict(session, [a], [b], bool(user)):
            raise Conflict(problem)
        return a.item_canonico_id
    left = members(session, a.item_canonico_id) if a.item_canonico_id else [a]
    right = members(session, b.item_canonico_id) if b.item_canonico_id else [b]
    if problem := group_conflict(session, left, right, bool(user)):
        raise Conflict(problem)
    if a.item_canonico_id and b.item_canonico_id:
        if not user:
            raise Conflict("Fusão entre itens mestres requer confirmação humana")
        return merge(session, a.item_canonico_id, b.item_canonico_id, user, "Pareamento aprovado").id
    canonical = promote(session, b if b.item_canonico_id else a, user=user)
    for row in (a, b):
        row.item_canonico_id = canonical.id
        record_price(session, row)
    canonical.atualizado_em = now()
    return canonical.id


def merge(session: Session, target_id: str, source_id: str, user: str, reason: str) -> Canonical:
    """Funde itens confirmados preservando o identificador e o evento de origem."""
    target, source = require(session, Canonical, target_id), require(session, Canonical, source_id)
    if target_id == source_id or target.status != "ATIVO" or source.status != "ATIVO":
        raise Conflict("Informe dois itens canônicos ativos e distintos")
    left, right = members(session, target_id), members(session, source_id)
    if problem := group_conflict(session, left, right, True):
        raise Conflict(problem)
    for row in right:
        row.item_canonico_id = target_id
        record_price(session, row)
    matches = list(session.scalars(select(Correspondence).where(Correspondence.item_canonico_id == source_id)))
    for match in matches:
        match.item_canonico_id = target_id
    source.status = "FUNDIDO"
    target.atualizado_em = now()
    evidence = {"origem": source_id, "destino": target_id, "justificativa": reason}
    for batch in {require(session, Quote, row.cotacao_id).lote_id for row in left + right}:
        audit(session, "ITENS_CANONICOS_FUNDIDOS", evidence, batch, user)
    return target


def catalog_entry(session: Session, canonical: Canonical) -> dict[str, Any]:
    """Expõe aliases com escopo por fornecedor e estatísticas por unidade e moeda."""
    aliases = []
    prices: dict[tuple[str, str, str | None], list[Decimal]] = defaultdict(list)
    for row in members(session, canonical.id):
        quote = require(session, Quote, row.cotacao_id)
        data = item_data(row)
        aliases.append({"fornecedor_id": quote.fornecedor_id, "item_id": row.id,
                        "codigo": data.original.codigo, "descricao": data.original.descricao,
                        "ean_gtin": data.ean_gtin, "codigo_interno": data.codigo_interno,
                        "referencia": data.referencia})
    for price in session.scalars(select(PriceHistory).where(PriceHistory.item_canonico_id == canonical.id)):
        prices[(price.fornecedor_id, price.unidade, price.moeda)].append(price.preco_unitario)
    stats = [{"fornecedor_id": vendor, "unidade": unit, "moeda": currency, "observacoes": len(values),
              "minimo": str(min(values)), "maximo": str(max(values)), "media": str(sum(values) / len(values))}
             for (vendor, unit, currency), values in prices.items()]
    return {**serialize(canonical), "aliases": aliases, "estatisticas_precos": stats}

