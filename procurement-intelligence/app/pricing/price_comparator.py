"""Comparação com unidade de venda, moeda e custos explicitamente documentados."""
from decimal import Decimal
from typing import Any

from app.models.schemas import ItemData, Terms
from app.normalization.price_parser import parse_price


def as_offer(row_id: str, supplier_id: str | None, supplier: str | None,
             data: ItemData, terms: Terms) -> dict[str, Any]:
    """Mantém preço anunciado e custo completo em campos independentes."""
    unit_price = data.preco_unitario_padronizado
    landed = None
    freight = data.frete_rateado if data.frete_rateado is not None else terms.frete_rateado
    if freight is None and terms.frete:
        try:
            if parse_price(terms.frete) == 0:
                freight = Decimal(0)
        except ValueError:
            pass
    tax = Decimal(0) if terms.preco_inclui_impostos is True else terms.imposto_adicional
    if (unit_price is not None and data.quantidade_por_embalagem and
            freight is not None and tax is not None and terms.desconto is not None):
        adjusted = unit_price + (freight + tax - terms.desconto) / data.quantidade_por_embalagem
        landed = adjusted if adjusted >= 0 else None
    return {
        "item_id": row_id, "fornecedor_id": supplier_id, "fornecedor": supplier,
        "descricao_original": data.original.descricao, "unidade": data.unidade_padronizada,
        "embalagem": data.embalagem, "quantidade": data.quantidade_por_embalagem,
        "quantidade_cotada": data.quantidade_cotada, "moeda": terms.moeda,
        "quantidade_disponivel": data.quantidade_disponivel, "aplicacao": data.original.aplicacao,
        "especificacoes": data.especificacoes,
        "preco_unitario": unit_price, "custo_unitario_completo": landed,
        "preco_por_unidade_venda": data.preco_original, "unidade_original": data.original.unidade,
        "frete": terms.frete, "frete_rateado": freight, "impostos": data.impostos or terms.impostos,
        "condicoes_pagamento": terms.condicoes_pagamento, "prazo_entrega": terms.prazo_entrega,
        "observacoes_comerciais": terms.observacoes,
        "prazo_dias": terms.prazo_dias, "pagamento_dias": terms.pagamento_dias,
        "codigo": data.original.codigo, "referencia": data.referencia, "ean": data.ean_gtin, "marca": data.marca,
        "preco_total": data.preco_total, "pagina": data.original.page, "linha": data.original.row,
        "avisos": data.avisos, "ausencias": data.ausencias,
    }


def sale_signature(offer: dict[str, Any]) -> tuple[Any, ...]:
    """Identifica a base comercial na qual dois preços podem ser comparados."""
    return tuple(offer[key] for key in ("moeda", "unidade", "embalagem", "quantidade"))


def compare(offers: list[dict[str, Any]]) -> dict[str, Any]:
    """Retorna uma decisão conservadora e economia contra o próximo fornecedor."""
    eligible = [offer for offer in offers if offer["fornecedor_id"] and
                offer["preco_unitario"] is not None and offer["moeda"] and
                offer["unidade"] and offer["embalagem"] and offer["quantidade"] and (
                    offer["quantidade_disponivel"] is None or
                    offer["quantidade_disponivel"] >= (offer["quantidade_cotada"] or 1))]
    signature = {sale_signature(offer) for offer in eligible}
    if len({o["fornecedor_id"] for o in eligible}) < 2 or len(signature) != 1:
        return dict(melhor_fornecedor=None, melhor_preco_unitario=None, economia_absoluta=None,
                    economia_percentual=None, status="SEM_COMPARACAO",
                    justificativa="São necessárias ofertas compatíveis, com preço e moeda, de dois fornecedores.")
    cost = "custo_unitario_completo" if all(o["custo_unitario_completo"] is not None for o in eligible) else "preco_unitario"
    ranked = sorted(eligible, key=lambda o: (
        o[cost], o["preco_unitario"], o["prazo_dias"] is None, o["prazo_dias"] or 0,
        o["pagamento_dias"] is None, -(o["pagamento_dias"] or 0), o["item_id"]))
    winner = ranked[0]
    other = next(o for o in ranked if o["fornecedor_id"] != winner["fornecedor_id"])
    savings = other[cost] - winner[cost]
    reason = ("Ordenação pelo custo unitário completo." if cost == "custo_unitario_completo" else
              "Ordenação pelo preço unitário anunciado. Há custos comerciais sem rateio completo.")
    return dict(melhor_fornecedor=winner["fornecedor"], melhor_preco_unitario=winner["preco_unitario"],
                melhor_custo_comparado=winner[cost], item_vencedor_id=winner["item_id"],
                moeda=winner["moeda"], unidade=winner["unidade"], base_comparacao=cost,
                economia_absoluta=savings, economia_percentual=savings / other[cost] if other[cost] else None,
                status="RECOMENDADO", justificativa=reason)

