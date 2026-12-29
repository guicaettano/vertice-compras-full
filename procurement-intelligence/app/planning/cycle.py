"""Adaptador para ciclos do piloto. Ofertas elegíveis em reais por volume."""
from datetime import datetime
from decimal import Decimal
from zoneinfo import ZoneInfo

from .scenarios import Delivery, Line, Offer, Scenario, invoice, simulate, validate_plan


def cents(value):
    if value is None:
        return None
    amount = Decimal(str(value)) * 100
    if not amount.is_finite() or amount != amount.to_integral_value() or amount < 0:
        raise ValueError("Use valores não negativos em reais com até duas casas decimais.")
    return int(amount)


def reais(value):
    return f"{Decimal(value) / 100:.2f}" if value is not None else None


def _independent_financial_check(source: Scenario, choice: dict, orcamento_cents: int | None) -> None:
    """Validação financeira independente após a otimização."""
    rechecked = validate_plan(source, [
        {"linha_id": item["linha_id"], "oferta_id": item["oferta_id"], "volumes": item["volumes"]}
        for item in choice["alocacoes"]
    ])
    groups = {d.id: d for d in source.entregas}
    gross_by_delivery = {}
    for item in choice["alocacoes"]:
        gross_by_delivery[item["entrega_id"]] = gross_by_delivery.get(item["entrega_id"], 0) + item["subtotal_centavos"]
    recomputed_known = sum(
        invoice(groups[d_id], amount)["conhecido_centavos"] for d_id, amount in gross_by_delivery.items()
    )
    if recomputed_known != choice["conhecido_centavos"] or rechecked["conhecido_centavos"] != recomputed_known:
        raise ValueError("Falha na reconciliação financeira independente da alocação.")
    if orcamento_cents is not None and recomputed_known > orcamento_cents:
        raise ValueError("Alocação ultrapassou o orçamento autorizado na validação financeira.")


def allocate(linhas, ofertas, orcamento, *, permitir_compra_parcial: bool = False):
    demands = [
        Line(id=line["sku"], sku=line["sku"], quantidade=int(line["quantidade"]),
             prioridade=int(line.get("prioridade", 3)), prazo_maximo_dias=line.get("prazo_maximo_dias"),
             marca_obrigatoria=line.get("marca_obrigatoria"),
             permitir_divisao=line.get("permitir_divisao", True))
        for line in linhas if int(line["quantidade"]) > 0
    ]
    if not demands:
        return {"total": "0.00", "pedidos": [], "faltas": [], "bloqueios": ["Lista sem demanda."]}
    orcamento_cents = cents(orcamento)
    groups, eligible = {}, {}
    for row in ofertas:
        supplier = row["cnpj"]
        discount = cents(row.get("desconto")) or 0
        delivery = Delivery(
            id=supplier, fornecedor=supplier, frete_centavos=cents(row.get("frete")),
            outros_custos_centavos=cents(row.get("outros_custos")),
            minimo_centavos=cents(row.get("minimo_pedido", 0)),
            desconto_centavos=discount,
            desconto_a_partir_centavos=discount or None,
        )
        if groups.setdefault(supplier, delivery) != delivery:
            raise ValueError("Condições de entrega divergentes para o mesmo fornecedor.")
        key = f'{supplier}/{row["sku"]}'
        if key in eligible:
            raise ValueError("Oferta repetida para o mesmo fornecedor e SKU.")
        eligible[key] = Offer(
            id=key, sku=row["sku"], entrega_id=supplier, preco_centavos=cents(row["preco"]),
            saldo_volumes=int(row["saldo"]), embalagem=int(row["embalagem"]),
            minimo_volumes=int(row.get("minimo_volumes", 1)), multiplo=int(row.get("multiplo", 1)),
            prazo_dias=int(row["prazo_dias"]) if row.get("prazo_dias") is not None else None,
            validade=row.get("validade"), marca=row.get("marca"),
        )
    source = Scenario(
        data_referencia=datetime.now(ZoneInfo("America/Bahia")).date(),
        linhas=demands, ofertas=list(eligible.values()), entregas=list(groups.values()),
        orcamento_centavos=orcamento_cents if permitir_compra_parcial else None,
    )
    report = simulate(source)
    choice = report["cenarios"][0]
    _independent_financial_check(source, choice, orcamento_cents if permitir_compra_parcial else None)
    orders = {}
    for bill in choice["pedidos"]:
        orders[bill["fornecedor"]] = {
            "cnpj": bill["fornecedor"], "subtotal": reais(bill["conhecido_centavos"]),
            "frete": reais(bill["frete_centavos"]), "outros_custos": reais(bill["outros_custos_centavos"]),
            "mercadoria": reais(bill["mercadoria_centavos"]), "desconto": reais(bill["desconto_centavos"]),
            "minimo_pedido": reais(groups[bill["entrega_id"]].minimo_centavos),
            "total": reais(bill["conhecido_centavos"]) if bill["completo"] else None,
            "itens": [],
        }
    for item in choice["alocacoes"]:
        offer = eligible[item["oferta_id"]]
        orders[item["entrega_id"]]["itens"].append({
            "sku": item["sku"], "quantidade": item["quantidade"], "volumes": item["volumes"],
            "embalagem": offer.embalagem, "preco": reais(offer.preco_centavos),
            "subtotal": reais(item["subtotal_centavos"]),
        })
    bloqueios = list(choice["bloqueios"])
    budget_shortages = [f for f in choice["faltas"] if "limite de orçamento" in f.get("motivo", "")]
    if orcamento_cents is not None:
        if choice["conhecido_centavos"] > orcamento_cents:
            bloqueios.append("Orçamento excedido. Revise a proposta.")
        elif budget_shortages and not permitir_compra_parcial:
            bloqueios.append("Orçamento insuficiente para atendimento integral; compra parcial não autorizada.")
    remaining_cents = (orcamento_cents - choice["conhecido_centavos"]) if orcamento_cents is not None else None
    explicacao_orcamento = None
    if orcamento_cents is not None:
        explicacao_orcamento = (
            f"Orçamento de R$ {reais(orcamento_cents)}: valor planejado R$ {reais(choice['conhecido_centavos'])}, "
            f"saldo de R$ {reais(remaining_cents)}."
        )
        if budget_shortages:
            explicacao_orcamento += (
                f" {len(budget_shortages)} item(ns) registrado(s) como necessidade não atendida por restrição orçamentária."
            )
    alternativas_pendentes = [
        {
            "sku": alt["sku"],
            "cnpj": alt["fornecedor"],
            "preco": reais(alt["preco_centavos"]),
            "embalagem": alt["embalagem"],
            "custos_pendentes": alt["custos_pendentes"],
            "motivo": alt["motivo"],
        }
        for alt in report.get("alternativas_pendentes", [])
    ]
    return {
        "total": reais(choice["total_centavos"]),
        "conhecido": reais(choice["conhecido_centavos"]),
        "orcamento": reais(orcamento_cents),
        "orcamento_restante": reais(remaining_cents),
        "explicacao_orcamento": explicacao_orcamento,
        "permitir_compra_parcial": permitir_compra_parcial,
        "pedidos": list(orders.values()),
        "faltas": choice["faltas"],
        "bloqueios": bloqueios,
        "mercadoria": reais(sum(bill["mercadoria_centavos"] for bill in choice["pedidos"])),
        "frete_conhecido": reais(sum(bill["frete_centavos"] or 0 for bill in choice["pedidos"])),
        "outros_custos_conhecidos": reais(sum(bill["outros_custos_centavos"] or 0 for bill in choice["pedidos"])),
        "descontos": reais(sum(bill["desconto_centavos"] for bill in choice["pedidos"])),
        "alternativas_pendentes": alternativas_pendentes,
        "fornecedores_eliminados": report.get("fornecedores_eliminados", []),
        "algoritmo": report["algoritmo"],
        "busca_limitada": report["busca_limitada"],
        "otimalidade_comprovada": report.get("otimalidade_comprovada", False),
    }
