"""Testes abrangentes da Fase 1: otimização comercial, grandes listas, custos desconhecidos e orçamento."""
import itertools
import random
import time
import tracemalloc
from collections import defaultdict
from datetime import date

import pytest

from app.planning.cycle import allocate
from app.planning.scenarios import Scenario, invoice, simulate, validate_plan


def _make_scenario(
    n_products: int,
    n_suppliers: int = 2,
    *,
    demand: int = 1,
    budget_cents: int | None = None,
    seed: int = 42,
):
    rng = random.Random(seed)
    lines = [
        {"id": f"L{i:04d}", "sku": f"SKU{i:04d}", "quantidade": demand, "prioridade": (i % 5) + 1}
        for i in range(n_products)
    ]
    deliveries = [
        {
            "id": f"D{s}",
            "fornecedor": f"Fornecedor {s}",
            "frete_centavos": s * 500,
            "outros_custos_centavos": 0,
            "minimo_centavos": 0,
        }
        for s in range(n_suppliers)
    ]
    offers = []
    for i in range(n_products):
        suppliers_for_item = n_suppliers if len(offers) + n_suppliers <= 1500 - max(0, n_products - i - 1) else 1
        for s in range(suppliers_for_item):
            offers.append({
                "id": f"O{i:04d}-{s}",
                "sku": f"SKU{i:04d}",
                "entrega_id": f"D{s}",
                "preco_centavos": 1000 + s * 100 + rng.randint(0, 50),
                "saldo_volumes": max(demand, 5),
                "embalagem": 1,
                "prazo_dias": 3 + s,
                "validade": "2026-12-31",
            })
    return Scenario.model_validate({
        "data_referencia": "2026-12-13",
        "linhas": lines,
        "ofertas": offers,
        "entregas": deliveries,
        "orcamento_centavos": budget_cents,
    })


def test_mandatory_1_1_large_list_redistribution_after_minimum_elimination():
    """Caso obrigatório 1.1: 101 produtos, A=R$ 9 (min R$ 1000), B=R$ 10 (min 0) -> B atende tudo por R$ 1010."""
    lines = [{"id": f"L{i:03d}", "sku": f"SKU{i:03d}", "quantidade": 1} for i in range(101)]
    offers = []
    for i in range(101):
        offers.append({
            "id": f"A-{i:03d}", "sku": f"SKU{i:03d}", "entrega_id": "A",
            "preco_centavos": 900, "saldo_volumes": 10, "embalagem": 1,
        })
        offers.append({
            "id": f"B-{i:03d}", "sku": f"SKU{i:03d}", "entrega_id": "B",
            "preco_centavos": 1000, "saldo_volumes": 10, "embalagem": 1,
        })
    scenario = Scenario.model_validate({
        "data_referencia": "2026-12-13",
        "linhas": lines,
        "ofertas": offers,
        "entregas": [
            {"id": "A", "fornecedor": "Fornecedor A", "frete_centavos": 0, "outros_custos_centavos": 0, "minimo_centavos": 100_000},
            {"id": "B", "fornecedor": "Fornecedor B", "frete_centavos": 0, "outros_custos_centavos": 0, "minimo_centavos": 0},
        ],
    })
    result = simulate(scenario)
    plan = result["cenarios"][0]
    assert result["busca_limitada"] is True
    assert result["otimalidade_comprovada"] is False
    assert plan["faltas"] == []
    assert plan["total_centavos"] == 101_000
    assert len(plan["alocacoes"]) == 101
    assert all(a["entrega_id"] == "B" for a in plan["alocacoes"])
    assert "Fornecedor A" in result["fornecedores_eliminados"]


def test_mandatory_1_1_cycle_adapter_redistribution():
    """Mesmo caso obrigatório 1.1 passando pelo adaptador cycle.allocate."""
    lines = [{"sku": f"SKU{i:03d}", "quantidade": 1} for i in range(101)]
    offers = []
    for i in range(101):
        offers.append({
            "cnpj": "11111111000101", "sku": f"SKU{i:03d}", "preco": "9.00",
            "saldo": 10, "embalagem": 1, "frete": "0.00", "outros_custos": "0.00", "minimo_pedido": "1000.00",
        })
        offers.append({
            "cnpj": "22222222000102", "sku": f"SKU{i:03d}", "preco": "10.00",
            "saldo": 10, "embalagem": 1, "frete": "0.00", "outros_custos": "0.00", "minimo_pedido": "0.00",
        })
    result = allocate(lines, offers, None)
    assert result["faltas"] == []
    assert result["bloqueios"] == []
    assert result["total"] == "1010.00"
    assert len(result["pedidos"]) == 1
    assert result["pedidos"][0]["cnpj"] == "22222222000102"


def test_mandatory_1_2_unknown_freight_prefers_complete_solution_and_keeps_alternative():
    """Caso obrigatório 1.2: 101 produtos, A=R$ 9 frete desconhecido, B=R$ 10 frete 0 -> B completo e A pendente."""
    lines = [{"id": f"L{i:03d}", "sku": f"SKU{i:03d}", "quantidade": 1} for i in range(101)]
    offers = []
    for i in range(101):
        offers.append({
            "id": f"A-{i:03d}", "sku": f"SKU{i:03d}", "entrega_id": "A",
            "preco_centavos": 900, "saldo_volumes": 10, "embalagem": 1,
        })
        offers.append({
            "id": f"B-{i:03d}", "sku": f"SKU{i:03d}", "entrega_id": "B",
            "preco_centavos": 1000, "saldo_volumes": 10, "embalagem": 1,
        })
    scenario = Scenario.model_validate({
        "data_referencia": "2026-12-13",
        "linhas": lines,
        "ofertas": offers,
        "entregas": [
            {"id": "A", "fornecedor": "Fornecedor A", "frete_centavos": None, "outros_custos_centavos": 0},
            {"id": "B", "fornecedor": "Fornecedor B", "frete_centavos": 0, "outros_custos_centavos": 0},
        ],
    })
    result = simulate(scenario)
    plan = result["cenarios"][0]
    assert plan["total_centavos"] == 101_000
    assert plan["bloqueios"] == []
    assert plan["faltas"] == []
    assert all(a["entrega_id"] == "B" for a in plan["alocacoes"])
    assert len(result["alternativas_pendentes"]) == 101
    assert all(alt["entrega_id"] == "A" and "frete" in alt["custos_pendentes"] for alt in result["alternativas_pendentes"])

    # Via adaptador cycle.allocate
    cycle_lines = [{"sku": f"SKU{i:03d}", "quantidade": 1} for i in range(101)]
    cycle_offers = []
    for i in range(101):
        cycle_offers.append({"cnpj": "A", "sku": f"SKU{i:03d}", "preco": "9.00", "saldo": 10, "embalagem": 1, "frete": None, "outros_custos": "0.00"})
        cycle_offers.append({"cnpj": "B", "sku": f"SKU{i:03d}", "preco": "10.00", "saldo": 10, "embalagem": 1, "frete": "0.00", "outros_custos": "0.00"})
    res = allocate(cycle_lines, cycle_offers, None)
    assert res["total"] == "1010.00"
    assert res["bloqueios"] == []
    assert len(res["alternativas_pendentes"]) == 101


def test_mandatory_1_3_budget_in_optimization_partial_and_blocked():
    """Caso obrigatório 1.3: orçamento R$ 10, dois produtos de R$ 9 -> 1 atendido (R$ 9, saldo R$ 1) se parcial autorizado; bloqueado caso contrário."""
    lines = [
        {"sku": "P2", "quantidade": 1, "prioridade": 3},
        {"sku": "P1", "quantidade": 1, "prioridade": 1},
    ]
    offers = [
        {"cnpj": "A", "sku": "P1", "preco": "9.00", "saldo": 5, "embalagem": 1, "frete": "0.00", "outros_custos": "0.00"},
        {"cnpj": "A", "sku": "P2", "preco": "9.00", "saldo": 5, "embalagem": 1, "frete": "0.00", "outros_custos": "0.00"},
    ]
    partial = allocate(lines, offers, "10.00", permitir_compra_parcial=True)
    assert partial["total"] == "9.00"
    assert partial["orcamento_restante"] == "1.00"
    assert partial["bloqueios"] == []
    assert partial["pedidos"][0]["itens"][0]["sku"] == "P1"
    assert len(partial["faltas"]) == 1
    assert partial["faltas"][0]["sku"] == "P2"
    assert "limite de orçamento" in partial["faltas"][0]["motivo"]
    assert "restrição orçamentária" in partial["explicacao_orcamento"]

    strict = allocate(lines, offers, "10.00", permitir_compra_parcial=False)
    assert strict["bloqueios"]


@pytest.mark.parametrize("n_products", [1, 10, 100, 101, 500, 1000])
def test_scales_and_records_performance(n_products):
    """Testa 1, 10, 100, 101, 500 e 1000 produtos medindo tempo e memória."""
    scenario = _make_scenario(n_products, n_suppliers=2)
    tracemalloc.start()
    t0 = time.perf_counter()
    result = simulate(scenario)
    elapsed = time.perf_counter() - t0
    _, peak = tracemalloc.get_traced_memory()
    tracemalloc.stop()

    plan = result["cenarios"][0]
    assert plan["faltas"] == []
    assert plan["bloqueios"] == []
    assert len(plan["alocacoes"]) == n_products
    assert elapsed < 10.0
    assert peak > 0


def test_combination_boundary_300_vs_303():
    """Testa exatamente 300 combinações (feixe) e mais de 300 combinações (caminho grande)."""
    s300 = _make_scenario(100, n_suppliers=3)  # 100 * 3 = 300
    r300 = simulate(s300)
    assert r300["algoritmo"] == "heuristica-v1"
    assert r300["cenarios"][0]["faltas"] == []

    s303 = _make_scenario(101, n_suppliers=3)  # 101 * 3 = 303 > 300
    r303 = simulate(s303)
    assert r303["algoritmo"] == "prioridade-v1"
    assert r303["busca_limitada"] is True
    assert r303["cenarios"][0]["faltas"] == []


def test_cascading_minimum_elimination_and_shared_freight():
    """Fornecedor A e C falham mínimo em cascata; frete compartilhado consolida em B."""
    n = 102
    lines = [{"id": f"L{i:03d}", "sku": f"SKU{i:03d}", "quantidade": 1} for i in range(n)]
    offers = []
    for i in range(n):
        if i < 50:
            offers.append({"id": f"A-{i}", "sku": f"SKU{i:03d}", "entrega_id": "A", "preco_centavos": 500, "saldo_volumes": 5, "embalagem": 1})
        if i >= 50:
            offers.append({"id": f"C-{i}", "sku": f"SKU{i:03d}", "entrega_id": "C", "preco_centavos": 600, "saldo_volumes": 5, "embalagem": 1})
        offers.append({"id": f"B-{i}", "sku": f"SKU{i:03d}", "entrega_id": "B", "preco_centavos": 1000, "saldo_volumes": 5, "embalagem": 1})
    scenario = Scenario.model_validate({
        "data_referencia": "2026-12-13",
        "linhas": lines,
        "ofertas": offers,
        "entregas": [
            {"id": "A", "fornecedor": "A", "frete_centavos": 0, "outros_custos_centavos": 0, "minimo_centavos": 50_000},  # max 50*500 = 25000 < 50000
            {"id": "C", "fornecedor": "C", "frete_centavos": 0, "outros_custos_centavos": 0, "minimo_centavos": 50_000},  # max 52*600 = 31200 < 50000
            {"id": "B", "fornecedor": "B", "frete_centavos": 1500, "outros_custos_centavos": 0, "minimo_centavos": 0},
        ],
    })
    res = simulate(scenario)
    plan = res["cenarios"][0]
    assert plan["faltas"] == []
    assert plan["total_centavos"] == 102 * 1000 + 1500
    assert sorted(res["fornecedores_eliminados"]) == ["A", "C"]


def test_packaging_multiples_shared_stock_expired_and_no_viable_solution():
    """Cobre embalagem/múltiplos, saldo compartilhado, oferta vencida e ausência de solução viável."""
    scenario = Scenario.model_validate({
        "data_referencia": "2026-12-13",
        "linhas": [
            {"id": "L1", "sku": "S1", "quantidade": 5, "prioridade": 1, "excesso_autorizado": 3},
            {"id": "L2", "sku": "S1", "quantidade": 4, "prioridade": 2, "excesso_autorizado": 2},
            {"id": "L3", "sku": "S2", "quantidade": 2, "prioridade": 3},
        ],
        "ofertas": [
            # L1+L2 compartilham oferta O1 (embalagem 2, multiplo 2 => 4, 8 unidades por passo)
            {"id": "O1", "sku": "S1", "entrega_id": "D1", "preco_centavos": 1000, "saldo_volumes": 4, "embalagem": 2, "multiplo": 2, "validade": "2026-12-20"},
            # Oferta vencida para S2
            {"id": "O2", "sku": "S2", "entrega_id": "D1", "preco_centavos": 500, "saldo_volumes": 10, "embalagem": 1, "validade": "2026-12-12"},
        ],
        "entregas": [{"id": "D1", "fornecedor": "F1", "frete_centavos": 0, "outros_custos_centavos": 0}],
    })
    plan = simulate(scenario)["cenarios"][0]
    # L1 (prioridade 1) consome 4 volumes (8 unidades <= 5+3) ou L1=4 vols e L2 fica sem saldo
    by_line = {a["linha_id"]: a for a in plan["alocacoes"]}
    assert by_line["L1"]["volumes"] == 4
    assert any(f["linha_id"] == "L2" for f in plan["faltas"])
    assert any(f["linha_id"] == "L3" and "oferta vencida" in f["motivo"] for f in plan["faltas"])

    # Ausência total de solução viável (todos abaixo do mínimo)
    infeasible = Scenario.model_validate({
        "data_referencia": "2026-12-13",
        "linhas": [{"id": f"L{i}", "sku": f"S{i}", "quantidade": 1} for i in range(105)],
        "ofertas": [{"id": f"O{i}", "sku": f"S{i}", "entrega_id": "D1", "preco_centavos": 100, "saldo_volumes": 1, "embalagem": 1} for i in range(105)],
        "entregas": [{"id": "D1", "fornecedor": "F1", "frete_centavos": 0, "outros_custos_centavos": 0, "minimo_centavos": 50_000}],
    })
    res = simulate(infeasible)
    assert res["cenarios"][0]["alocacoes"] == []
    assert len(res["cenarios"][0]["faltas"]) == 105
    assert "Nenhum volume alocado." in res["cenarios"][0]["bloqueios"]


def test_rupture_priority_and_determinism():
    """Prioridade 1 (ruptura) vence prioridade 5; execuções equivalentes reordenadas são determinísticas."""
    lines = [
        {"id": "B-low", "sku": "S1", "quantidade": 2, "prioridade": 5},
        {"id": "A-high", "sku": "S1", "quantidade": 2, "prioridade": 1},
    ]
    offers = [
        {"id": "O1", "sku": "S1", "entrega_id": "D1", "preco_centavos": 500, "saldo_volumes": 2, "embalagem": 1},
    ]
    deliveries = [{"id": "D1", "fornecedor": "F1", "frete_centavos": 0, "outros_custos_centavos": 0}]
    s1 = Scenario.model_validate({"data_referencia": "2026-12-13", "linhas": lines, "ofertas": offers, "entregas": deliveries})
    s2 = Scenario.model_validate({"data_referencia": "2026-12-13", "linhas": list(reversed(lines)), "ofertas": offers, "entregas": deliveries})
    r1 = simulate(s1)
    r2 = simulate(s2)
    assert r1 == r2
    assert r1["cenarios"][0]["alocacoes"][0]["linha_id"] == "A-high"
    assert r1["cenarios"][0]["faltas"][0]["linha_id"] == "B-low"


def test_compare_against_exact_enumeration_small_scenarios():
    """Compara o algoritmo com enumeração exata por força bruta em cenários sintéticos pequenos."""
    scenario = Scenario.model_validate({
        "data_referencia": "2026-12-13",
        "linhas": [
            {"id": "L1", "sku": "S1", "quantidade": 2, "prioridade": 1},
            {"id": "L2", "sku": "S2", "quantidade": 2, "prioridade": 2},
            {"id": "L3", "sku": "S3", "quantidade": 1, "prioridade": 3},
        ],
        "ofertas": [
            {"id": "A1", "sku": "S1", "entrega_id": "A", "preco_centavos": 900, "saldo_volumes": 3, "embalagem": 1},
            {"id": "B1", "sku": "S1", "entrega_id": "B", "preco_centavos": 1000, "saldo_volumes": 3, "embalagem": 1},
            {"id": "A2", "sku": "S2", "entrega_id": "A", "preco_centavos": 900, "saldo_volumes": 3, "embalagem": 1},
            {"id": "B2", "sku": "S2", "entrega_id": "B", "preco_centavos": 1000, "saldo_volumes": 3, "embalagem": 1},
            {"id": "B3", "sku": "S3", "entrega_id": "B", "preco_centavos": 800, "saldo_volumes": 3, "embalagem": 1},
        ],
        "entregas": [
            {"id": "A", "fornecedor": "A", "frete_centavos": 1500, "outros_custos_centavos": 0, "minimo_centavos": 2000},
            {"id": "B", "fornecedor": "B", "frete_centavos": 0, "outros_custos_centavos": 0, "minimo_centavos": 0},
        ],
        "orcamento_centavos": 5000,
    })

    # Enumeração exata de todas as alocações válidas
    best_exact = None
    lines = sorted(scenario.linhas, key=lambda l: (l.prioridade, l.id))
    by_sku = defaultdict(list)
    for o in scenario.ofertas:
        by_sku[o.sku].append(o)

    line_choices = []
    for line in lines:
        opts = []
        offers_for_sku = by_sku[line.sku]
        ranges = [range(0, min(o.saldo_volumes, line.quantidade) + 1) for o in offers_for_sku]
        for counts in itertools.product(*ranges):
            if sum(c * o.embalagem for c, o in zip(counts, offers_for_sku)) <= line.quantidade:
                opts.append([(line.id, o.id, c) for c, o in zip(counts, offers_for_sku) if c > 0])
        line_choices.append(opts)

    for combo in itertools.product(*line_choices):
        allocs = [item for sub in combo for item in sub]
        try:
            plan = validate_plan(scenario, [{"linha_id": l, "oferta_id": o, "volumes": n} for l, o, n in allocs])
        except ValueError:
            continue
        short_tuple = tuple(
            next((f["quantidade"] for f in plan["faltas"] if f["linha_id"] == l.id), 0)
            for l in lines
        )
        key = (short_tuple, plan["total_centavos"] is None, plan["conhecido_centavos"])
        if best_exact is None or key < best_exact[0]:
            best_exact = (key, plan)

    algo_plan = simulate(scenario)["cenarios"][0]
    algo_short = tuple(
        next((f["quantidade"] for f in algo_plan["faltas"] if f["linha_id"] == l.id), 0)
        for l in lines
    )
    algo_key = (algo_short, algo_plan["total_centavos"] is None, algo_plan["conhecido_centavos"])
    assert algo_key == best_exact[0]
