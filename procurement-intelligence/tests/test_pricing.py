"""Comparação de custo e tratamento de dados comerciais ausentes."""
from decimal import Decimal

from app.models.schemas import Terms
from app.pricing.price_comparator import as_offer, compare
from tests.test_matching import item


def test_recommendation_respects_freight() -> None:
    data = item("Parafuso caixa com 12", preco_unitario="120,00")
    adjusted = Terms(moeda="BRL", frete_rateado=Decimal(24), imposto_adicional=Decimal(0), desconto=Decimal(0))
    alternate = Terms(moeda="BRL", frete_rateado=Decimal(0), preco_inclui_impostos=True, desconto=Decimal(0))
    first = as_offer("a", "A", "Fornecedor A", data, adjusted)
    second = as_offer("b", "B", "Fornecedor B", item("Parafuso caixa com 12", preco_unitario="132,00"), alternate)
    recommendation = compare([first, second])
    assert first["preco_unitario"] == Decimal("10")
    assert recommendation["melhor_fornecedor"] == "Fornecedor B"
    assert recommendation["economia_absoluta"] == Decimal("1")
    second["embalagem"] = "pacote"
    assert compare([first, second])["status"] == "SEM_COMPARACAO"

