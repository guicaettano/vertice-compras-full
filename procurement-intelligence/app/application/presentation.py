"""Apresentação do MVP: dois agentes visíveis e classificação comercial da lista."""
from decimal import Decimal
from typing import Any

from app.catalog.stock_erp import STORES
from app.workflows.purchase_cycle import view

VISIBLE_AGENTS = (
    {
        "id": "demanda",
        "nome": "Demanda e pedidos",
        "responsabilidade": "Consulta o estoque da loja, calcula necessidades e monta a lista de pedidos.",
        "agentes_internos": ["estoque"],
        "ferramentas": [
            "listar_lojas", "consultar_estoque", "consultar_vendas", "consultar_devolucoes",
            "consultar_recomendacoes", "consultar_pedidos_abertos", "calcular_cobertura",
            "identificar_rupturas", "identificar_excesso", "calcular_necessidades", "criar_lista_preliminar",
        ],
    },
    {
        "id": "comparacao",
        "nome": "Comparação de cotações",
        "responsabilidade": "Recebe cotações, identifica peças, compara condições e gera pedidos por fornecedor.",
        "agentes_internos": ["cotacao", "comprador"],
        "ferramentas": [
            "consultar_lista_compra", "listar_fornecedores", "consultar_ofertas_existentes",
            "consultar_identidade", "simular_cenarios", "preparar_proposta",
        ],
    },
)

SITUATION_LABELS = {
    "em_ruptura": "Em ruptura",
    "risco_de_ruptura": "Risco de ruptura",
    "reposicao_necessaria": "Reposição necessária",
    "estoque_saudavel": "Estoque saudável",
    "estoque_excessivo": "Estoque excessivo",
    "dados_insuficientes": "Dados insuficientes",
}

MATCH_LABELS = {
    "elegivel": "Correspondência automática elegível",
    "revisao": "Revisão necessária",
    "bloqueada": "Incompatível",
    "recusada": "Recusada",
}


def classify_line(line: dict[str, Any], cobertura_desejada: int | None = None) -> tuple[str, str]:
    coverage = line.get("resultado_cobertura") or {}
    pending = list(coverage.get("pendencias") or [])
    if line.get("situacao") in SITUATION_LABELS and line.get("motivo_sugestao"):
        return line["situacao"], line["motivo_sugestao"]
    if line.get("situacao") == "dados_insuficientes" or coverage.get("estado") in {"bloqueada", "provisoria"}:
        reason = pending[0] if pending else line.get("motivo_sugestao") or "Dados críticos inconsistentes ou incompletos."
        return "dados_insuficientes", reason
    saldo = int(line.get("saldo") or 0)
    need = int(line.get("quantidade_sugerida") or 0)
    alvo = int(line.get("alvo") or 0)
    vendas = line.get("vendas_periodo")
    if not coverage and str(line.get("origem", "")).startswith("manual"):
        return ("reposicao_necessaria", "Quantidade informada pelo comprador.") if need else (
            "dados_insuficientes", "Quantidade de compra ainda não informada.")
    if saldo <= 0:
        reason = "Saldo disponível zerado ou negativo."
        if vendas == 0:
            reason += " Sem vendas no período: se a peça esteve sem estoque, a demanda pode estar subestimada."
        return "em_ruptura", reason
    risco = coverage.get("risco")
    atual = coverage.get("cobertura_atual")
    if risco or (atual is not None and cobertura_desejada and atual < cobertura_desejada):
        return "risco_de_ruptura", "A cobertura atual não alcança o horizonte desejado."
    if need > 0:
        return "reposicao_necessaria", f"Sugestão de {need} {line.get('unidade', 'UN')} para atingir o alvo {alvo}."
    if alvo and saldo > alvo:
        return "estoque_excessivo", f"Saldo {saldo} acima do alvo {alvo}."
    return "estoque_saudavel", "Saldo cobre o horizonte calculado."


def line_totals(line: dict[str, Any]) -> dict[str, Any]:
    qty = int(line.get("quantidade") or 0) if not line.get("excluida") else 0
    cost = line.get("custo_referencia")
    subtotal = None
    if cost is not None and qty:
        subtotal = format((Decimal(str(cost)) * qty).quantize(Decimal("0.01")), ".2f")
    return {"quantidade_decidida": qty, "subtotal_estimado": subtotal}


def enrich_cycle(session, cycle) -> dict[str, Any]:
    data = view(session, cycle)
    cobertura = (data.get("filtros") or {}).get("cobertura_dias")
    if data["modo"] == "cobertura":
        first = next((row.get("resultado_cobertura") for row in data["linhas"] if row.get("resultado_cobertura")), None)
        cobertura = first.get("politica", {}).get("cobertura_dias") if first else cobertura
    rupture = need = review = missing_cost = known_cents = known_count = 0
    enriched = []
    for row in data["linhas"]:
        code, reason = classify_line(row, cobertura)
        money = line_totals(row)
        item = {
            **row,
            "situacao": code,
            "situacao_rotulo": SITUATION_LABELS[code],
            "motivo_sugestao": row.get("motivo_sugestao") or reason,
            **money,
            "consumo_medio": row.get("consumo_medio") or (row.get("resultado_cobertura") or {}).get("taxa"),
            "dias_cobertura": row.get("dias_cobertura") or (row.get("resultado_cobertura") or {}).get("cobertura_atual"),
            "vendas_periodo": row.get("vendas_periodo"),
        }
        if item.get("excluida"):
            item["quantidade"] = 0
        if code == "em_ruptura":
            rupture += 1
        if int(item.get("quantidade") or 0) > 0:
            need += 1
        if code == "dados_insuficientes":
            review += 1
        if int(item.get("quantidade") or 0) > 0 and item.get("custo_referencia") is None:
            missing_cost += 1
        elif money["subtotal_estimado"]:
            known_cents += int(Decimal(money["subtotal_estimado"]) * 100)
            known_count += 1
        enriched.append(item)
    data["linhas"] = enriched
    data["resumo"] = {
        "produtos_analisados": len(enriched),
        "produtos_em_ruptura": rupture,
        "produtos_com_necessidade": need,
        "produtos_aguardando_conferencia": review,
        "custo_estimado_conhecido": format(Decimal(known_cents) / 100, ".2f") if known_count else None,
        "produtos_sem_preco_referencia": missing_cost,
        "ultima_sincronizacao": (data.get("proveniencia") or {}).get("ultima_sincronizacao"),
        "modo_analise": data.get("modo_analise", data["modo"]),
    }
    data["loja_nome"] = STORES[data["loja_id"]].name if data["loja_id"] in STORES else data["loja_id"]
    return data


def visible_agents(provider: dict[str, Any]) -> dict[str, Any]:
    return {
        "provedor": provider,
        "agentes_visiveis": [{**item, "provedor": provider} for item in VISIBLE_AGENTS],
        "coordenador": "infraestrutura_interna",
    }
