"""Vetor de atributos compartilhado por treino, auditoria e inferência."""
from decimal import Decimal

from rapidfuzz import fuzz

from app.matching.fuzzy_matcher import scores
from app.matching.rule_matcher import compatibility
from app.models.schemas import ItemData


def features(a: ItemData, b: ItemData, cosine: float | None = None) -> dict[str, float | None]:
    """Representa valores numéricos ausentes como None."""
    def eq(key: str) -> float:
        value = getattr(a, key)
        return float(value is not None and value == getattr(b, key))

    def gap(x: Decimal | None, y: Decimal | None) -> float | None:
        if x is None or y is None:
            return None
        return float(abs(x - y) / max(x, y)) if max(x, y) else 0.0

    left, right = a.descricao_normalizada, b.descricao_normalizada
    x, y = set(left.split()), set(right.split())
    specifications = a.especificacoes.keys() | b.especificacoes.keys()
    return {
        **scores(left, right), "cosine_similarity_embedding": cosine,
        "mesma_marca": eq("marca"),
        "marca_similar": fuzz.ratio(a.marca, b.marca) / 100 if a.marca and b.marca else None,
        "mesma_unidade": eq("unidade_padronizada"), "mesma_embalagem": eq("embalagem"),
        "mesma_quantidade": eq("quantidade_por_embalagem"),
        "diferenca_percentual_quantidade": gap(a.quantidade_por_embalagem, b.quantidade_por_embalagem),
        "codigo_igual": eq("codigo_interno"), "ean_igual": eq("ean_gtin"),
        "referencia_igual": eq("referencia"), "modelo_igual": eq("modelo"),
        "diferenca_percentual_preco_unitario": gap(a.preco_unitario_padronizado, b.preco_unitario_padronizado),
        "mesma_categoria": eq("categoria"), "intersecao_tokens": float(len(x & y)),
        "jaccard_tokens": len(x & y) / len(x | y) if x | y else 0.0,
        "tamanho_descricao_a": float(min(len(left), len(right))),
        "tamanho_descricao_b": float(max(len(left), len(right))),
        "presenca_especificacao_tecnica": float(bool(specifications)),
        "especificacao_tecnica_compativel": float(not (specifications & compatibility(a, b).keys()))
        if specifications else None,
    }

