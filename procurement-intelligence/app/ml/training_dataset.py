"""Pares revisados, deduplicação e agrupamento para avaliação."""
import csv
from collections.abc import Iterable
from pathlib import Path
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models.entities import TrainingLabel
from app.models.schemas import ItemData


def read_pairs(path: Path, session: Session) -> list[tuple[ItemData, ItemData, int]]:
    """Combina pares importados e revisões com precedência da decisão humana."""
    pairs: dict[tuple[str, str], tuple[ItemData, ItemData, int]] = {}

    def add(a: ItemData, b: ItemData, label: int) -> None:
        if label not in {0, 1}:
            raise ValueError("Target de treinamento deve ser 0 ou 1")
        left, right = sorted((a, b), key=lambda item: item.model_dump_json())
        pairs[(left.model_dump_json(), right.model_dump_json())] = (left, right, label)

    if path.exists():
        with path.open(encoding="utf-8-sig", newline="") as stream:
            for row in csv.DictReader(stream):
                add(ItemData.model_validate_json(row["item_a"]), ItemData.model_validate_json(row["item_b"]),
                    int(row["target"]))
    for label in session.scalars(select(TrainingLabel).order_by(TrainingLabel.criado_em, TrainingLabel.correspondencia_id)):
        add(ItemData.model_validate(label.item_a), ItemData.model_validate(label.item_b), label.target)
    return list(pairs.values())


def groups(pairs: Iterable[tuple[ItemData, ItemData, Any]]) -> list[int]:
    """Agrupa pares que compartilham uma oferta, evitando vazamento no split."""
    parents: dict[str, str] = {}

    def root(key: str) -> str:
        parents.setdefault(key, key)
        while key != parents[key]:
            parents[key] = parents[parents[key]]
            key = parents[key]
        return key

    def key(item: ItemData) -> str:
        return item.ean_gtin or item.codigo_interno or item.descricao_normalizada

    keys = [tuple(map(key, (a, b))) for a, b, _ in pairs]
    for a, b in keys:
        parents[root(b)] = root(a)
    indices = {group: i for i, group in enumerate(sorted({root(a) for a, _ in keys}))}
    return [indices[root(a)] for a, _ in keys]

