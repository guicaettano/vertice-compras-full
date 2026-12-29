"""Recuperação em lotes por fornecedor, com inclusão de códigos exatos."""
from collections.abc import Iterator
from itertools import combinations

from rapidfuzz import fuzz, process

from app.matching.rule_matcher import identifiers
from app.matching.sprocket_matcher import sprocket_key
from app.models.schemas import ItemData

Offer = tuple[str, str, ItemData]


def candidates(offers: list[Offer], cutoff: float, top_n: int) -> Iterator[tuple[str, str]]:
    """Reúne top N em ambas as direções sem repetir pares."""
    vendors: dict[str, list[Offer]] = {}
    for offer in offers:
        vendors.setdefault(offer[1], []).append(offer)
    sprockets = {key: sprocket_key(item) for key, _, item in offers}
    for left, right in combinations(vendors.values(), 2):
        pairs: set[tuple[str, str]] = set()
        for source, target in ((left, right), (right, left)):
            texts = [row[2].descricao_normalizada for row in target]
            for offset in range(0, len(source), 128):
                part = source[offset:offset + 128]
                matrix = process.cdist([row[2].descricao_normalizada for row in part], texts,
                                       scorer=fuzz.WRatio, score_cutoff=cutoff)
                for row, similarities in zip(part, matrix, strict=True):
                    order = sorted(range(len(target)), key=lambda index: (-similarities[index], target[index][0]))
                    selected = {index for index in order[:top_n] if similarities[index] > 0 or cutoff == 0}
                    selected.update(index for index, other in enumerate(target) if identifiers(row[2], other[2]))
                    if key := sprockets[row[0]]:
                        selected.update(index for index, other in enumerate(target) if sprockets[other[0]] == key)
                    pairs.update(tuple(sorted((row[0], target[index][0]))) for index in selected)
        yield from sorted(pairs)

