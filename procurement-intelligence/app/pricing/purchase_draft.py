"""Rascunhos pelo menor preço cotado por unidade de venda."""
from collections.abc import Sequence
from decimal import Decimal
from typing import Any

from app.models.schemas import PurchaseLine
from app.pricing.price_comparator import sale_signature


def draft_purchase(offers: list[dict[str, Any]], lines: Sequence[PurchaseLine]) -> dict[str, Any]:
    """Coteja a demanda com o catálogo aprovado e agrupa as escolhas por cotação."""
    by_id = {offer["item_id"]: offer for offer in offers}
    products: dict[str, list[dict[str, Any]]] = {}
    for offer in offers:
        key = offer["item_canonico"] or offer["item_id"]
        products.setdefault(key, []).append(offer)

    compared = []
    pending = []
    orders: dict[str, dict[str, Any]] = {}
    seen: set[str] = set()
    for line in lines:
        anchor = by_id.get(line.oferta_id)
        if anchor is None:
            raise ValueError("Selecione uma oferta que pertença ao lote.")
        key = anchor["item_canonico"] or anchor["item_id"]
        if key in seen:
            raise ValueError("Informe uma quantidade total por produto na lista.")
        seen.add(key)
        requested = {
            "produto": anchor["descricao_original"],
            "referencia": anchor["referencia"] or anchor["codigo"],
            "quantidade": line.quantidade,
            "apresentacao": anchor["embalagem"],
        }
        signature = sale_signature(anchor)
        if not all(signature):
            pending.append({**requested, "motivo": "Confirme a unidade de venda ou a embalagem dessa peça."})
            continue
        candidates = []
        for offer in products[key]:
            if not offer["fornecedor_id"] or sale_signature(offer) != signature:
                continue
            price, quoted = offer["preco_por_unidade_venda"], offer["quantidade_cotada"]
            available = offer["quantidade_disponivel"]
            if price is None or quoted is None or quoted < line.quantidade:
                continue
            if available is not None and available < line.quantidade:
                continue
            candidates.append(offer)
        if not candidates:
            pending.append({**requested, "motivo": "A quantidade pedida precisa de uma oferta válida nessa apresentação."})
            continue

        ranked = sorted(candidates, key=lambda offer: (offer["preco_por_unidade_venda"], offer["item_id"]))
        distinct: dict[str, dict[str, Any]] = {}
        for offer in ranked:
            distinct.setdefault(offer["fornecedor_id"], offer)
        winner, *others = distinct.values()
        cost = winner["preco_por_unidade_venda"]
        savings = others[0]["preco_por_unidade_venda"] - cost if others else None
        order_line = {
            **requested, "codigo_pedido": winner["codigo"], "preco_venda": cost, "subtotal": cost * line.quantidade,
            "estoque_informado": winner["quantidade_disponivel"],
        }
        order = orders.setdefault(winner["cotacao_id"], {
            "fornecedor": winner["fornecedor"], "arquivo_pdf": winner["arquivo_pdf"],
            "moeda": winner["moeda"], "subtotal": Decimal(0), "frete_informado": winner["frete"], "itens": [],
        })
        order["itens"].append(order_line)
        order["subtotal"] += order_line["subtotal"]
        compared.append({
            **requested, "moeda": winner["moeda"], "fornecedor_escolhido": winner["fornecedor"],
            "economia_unitaria": savings, "economia_na_quantidade": savings * line.quantidade if savings is not None else None,
            "ofertas": [
                {"fornecedor": offer["fornecedor"], "codigo": offer["codigo"], "preco_venda": offer["preco_por_unidade_venda"]}
                for offer in distinct.values()
            ],
        })
    return {"comparacoes": compared, "pedidos": list(orders.values()), "pendencias": pending}

