"""Cobertura de texto, unidades, precisão e preços inválidos."""
from decimal import Decimal

import pytest

from app.models.schemas import RawItem
from app.normalization.attribute_extractor import extract_attributes
from app.normalization.price_parser import parse_price
from app.normalization.text_normalizer import normalize
from app.normalization.unit_parser import parse_unit


@pytest.mark.parametrize("value", ["R$ 1.234,56", "1234,56", "1.234,56", "R$1234.56"])
def test_brl(value: str) -> None:
    assert parse_price(value) == Decimal("1234.56")


def test_text() -> None:
    assert normalize("  CIMENTO CP-II 50kg, 220V  ") == "cimento cp ii 50 quilograma 220 v"
    assert normalize("Parafuso 1/2 pol, aço 304") == "parafuso 1/2 polegada aco 304"


@pytest.mark.parametrize(("text", "expected"), [
    ("Prego caixa com 12", ("unidade", "caixa", Decimal(12))),
    ("Água caixa 18L", ("litro", "caixa", Decimal(18))),
    ("Farinha pacote 1000g", ("quilograma", "pacote", Decimal(1))),
    ("Fardo 10un", ("unidade", "fardo", Decimal(10))),
    ("Rolo 100 metros", ("metro", "rolo", Decimal(100))),
])
def test_package(text: str, expected: tuple[str, str, Decimal]) -> None:
    assert parse_unit(text) == expected


def test_sale_price_and_errors() -> None:
    item = RawItem(descricao="Cimento saco 50kg", quantidade="2", preco_total="65,80", page=1, row=1)
    assert extract_attributes(item).preco_unitario_padronizado == Decimal("0.658")
    result = extract_attributes(item.model_copy(update={"preco_unitario": "erro"}))
    assert result.preco_unitario_padronizado is None
    assert result.avisos

