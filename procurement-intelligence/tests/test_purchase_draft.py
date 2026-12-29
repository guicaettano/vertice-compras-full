"""Comparação por quantidade com ofertas de qualquer fornecedor do lote."""
from decimal import Decimal

import pytest

from app.models.schemas import PurchaseLine
from app.pricing.purchase_draft import draft_purchase


def make_offer(key: str, vendor: str, price: str, quoted: int, stock: int | None = None,
               packaging: str = "avulso", canonical: str | None = "produto") -> dict[str, object]:
    return {
        "item_id": key, "fornecedor_id": vendor, "fornecedor": vendor, "cotacao_id": vendor,
        "arquivo_pdf": f"{vendor}.pdf", "item_canonico": canonical, "marca": "Corteco",
        "descricao_original": "Retentor", "referencia": "REF", "codigo": f"SKU-{key}",
        "moeda": "BRL", "unidade": "unidade", "embalagem": packaging, "quantidade": Decimal(1),
        "preco_por_unidade_venda": Decimal(price), "quantidade_cotada": quoted,
        "quantidade_disponivel": stock, "frete": None,
    }


def test_selection_by_unit_price_checks_quantity_and_identity() -> None:
    offers = [
        make_offer("a", "Fornecedor X", "50.00", 10),
        make_offer("b", "Fornecedor Y", "45.00", 10, 8),
        make_offer("c", "Fornecedor Z", "49.00", 10),
        make_offer("insufficient", "Fornecedor W", "44.00", 10, 2),
        make_offer("unconfirmed", "Fornecedor J", "30.00", 10, canonical=None),
        make_offer("box", "Fornecedor K", "40.00", 10, packaging="caixa"),
    ]
    result = draft_purchase(offers, [PurchaseLine(oferta_id="a", quantidade=3)])
    comparison, = result["comparacoes"]
    assert [offer["fornecedor"] for offer in comparison["ofertas"]] == [
        "Fornecedor Y", "Fornecedor Z", "Fornecedor X",
    ]
    assert comparison["economia_na_quantidade"] == Decimal("12.00")
    order, = result["pedidos"]
    assert order["subtotal"] == Decimal("135.00")
    assert order["itens"][0]["codigo_pedido"] == "SKU-b"
    assert not result["pendencias"]


def test_collects_pending_and_rejects_duplicate_demand() -> None:
    offers = [make_offer("a", "X", "50", 1), make_offer("b", "Y", "49", 1)]
    result = draft_purchase(offers, [PurchaseLine(oferta_id="a", quantidade=2)])
    assert result["pendencias"][0]["quantidade"] == 2
    assert not result["pedidos"]
    with pytest.raises(ValueError, match="quantidade total"):
        draft_purchase(offers, [PurchaseLine(oferta_id=i, quantidade=1) for i in ("a", "b")])

