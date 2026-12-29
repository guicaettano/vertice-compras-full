"""Regressões sintéticas isoladas das referências históricas."""
from fastapi import FastAPI
from fastapi.testclient import TestClient
import pytest
from pydantic import ValidationError

from app.planning import allocate, coverage, line_from_coverage, router
from app.planning.scenarios import Scenario, simulate, validate_plan
from tests.test_replenishment import replenishment_app


@pytest.fixture
def snapshot():
    return dict(
        sku="0001", unidade="UN", data_corte="2026-12-13", saldo=14, reservas=2,
        entradas=[dict(id="aberto", dia=4, pendente=10, confirmada=True)],
        janelas=[dict(dias=30, vendas=62, devolucoes=2, dias_observados=30)],
    )


POLICY = dict(prazo_dias=5, cobertura_dias=20, seguranca_dias=3)


def test_horizon_and_late_arrival(snapshot):
    snapshot["janelas"].append(dict(dias=60, vendas=90, devolucoes=0, dias_observados=60))
    result = coverage(snapshot, POLICY)
    assert result["inicio"] == "2026-11-13"
    assert result["fim_exclusivo"] == "2026-12-13"
    assert result["taxa"] == 2 and result["cobertura_atual"] == 6
    assert result["necessidade"] == 34 and result["alvo"] == 56
    assert result["projecao"][3]["saldo"] == 14
    assert not result["risco"] and not result["avisos"]
    snapshot["entradas"][0]["dia"] = 28
    result = coverage(snapshot, POLICY)
    assert result["necessidade"] == 44 and "excesso" in result["avisos"][0]
    snapshot.update(tipo_saldo="disponivel", saldo=2)
    assert coverage(snapshot, POLICY)["risco"] == {"dia": 2, "data": "2026-12-14", "quantidade": 2}


def test_quality_and_zero(snapshot):
    window = snapshot["janelas"][0]
    window.update(vendas=2)
    result = coverage(snapshot, POLICY)
    assert result["necessidade"] == 0 and result["cobertura_atual"] is None
    window.pop("dias_observados")
    assert coverage(snapshot, POLICY)["necessidade"] is None
    window.update(vendas=3)
    assert coverage(snapshot, dict(POLICY, seguranca_dias=5))["alvo"] == 1
    snapshot.pop("entradas")
    assert coverage(snapshot, POLICY)["estado"] == "provisoria"
    snapshot.pop("reservas")
    assert coverage(snapshot, POLICY)["estado"] == "bloqueada"


@pytest.mark.parametrize("change", [
    {"dias_observados": 0}, {"vendas": 0}, {"unidade": "CX"}, {"completa": False}, {"vendas": None},
])
def test_inconsistent_window(snapshot, change):
    snapshot["janelas"][0].update(change)
    result = coverage(snapshot, POLICY)
    assert result["pendencias"] and result["necessidade"] is None


def test_duplicate_inbound(snapshot):
    snapshot["entradas"] *= 2
    with pytest.raises(ValidationError):
        coverage(snapshot, POLICY)


def test_server_recomputes_coverage_line(snapshot):
    line = dict(sku="0001", unidade="UN", saldo=12, entrada_elegivel=10, alvo=56,
                simulacao=dict(leitura=snapshot, politica=POLICY))
    result = line_from_coverage(line)
    assert result["quantidade"] == result["quantidade_sugerida"] == 34
    assert result["resultado_cobertura"]["taxa"] == 2
    for invalid in (dict(sku="0002"), dict(alvo=1), dict(entrada_elegivel=0), dict(quantidade=4)):
        with pytest.raises(ValueError):
            line_from_coverage(dict(line, **invalid))
    snapshot.pop("entradas")
    with pytest.raises(ValueError):
        line_from_coverage(line)


@pytest.fixture
def case():
    return dict(
        data_referencia="2026-12-13",
        linhas=[dict(id="1", sku="0001", quantidade=34, excesso_autorizado=2)],
        ofertas=[
            dict(id="a", sku="0001", entrega_id="A", preco_centavos=5400, saldo_volumes=6,
                 embalagem=6, prazo_dias=5, validade="2026-12-13"),
            dict(id="b", sku="0001", entrega_id="B", preco_centavos=1000, saldo_volumes=34,
                 embalagem=1, prazo_dias=5, validade="2026-12-14"),
        ],
        entregas=[
            dict(id="A", fornecedor="A", frete_centavos=4000, outros_custos_centavos=0),
            dict(id="B", fornecedor="B", frete_centavos=0, outros_custos_centavos=0),
        ],
    )


def item(key, n, line="1"):
    return dict(linha_id=line, oferta_id=key, volumes=n)


def test_freight_and_excess(case):
    source = Scenario.model_validate(case)
    orders = simulate(source)["cenarios"]
    assert len(orders) == 1 and orders[0]["total_centavos"] == 34000
    boxes = validate_plan(source, [item("a", 6)])
    assert boxes["total_centavos"] == 36400 and boxes["excessos"][0]["quantidade"] == 2
    assert validate_plan(source, [item("a", 5), item("b", 4)])["total_centavos"] == 35000
    case["linhas"].append(dict(id="2", sku="0002", quantidade=1))
    case["ofertas"].append(dict(case["ofertas"][0], id="c", sku="0002", embalagem=1, preco_centavos=100))
    combined = simulate(Scenario.model_validate(case))["cenarios"][0]
    assert combined["total_centavos"] == 31000 + 4000 + 100
    case["entregas"][1].update(minimo_centavos=4100)
    with pytest.raises(ValueError, match="Mínimo"):
        validate_plan(Scenario.model_validate(case), [item("a", 5), item("b", 4)])


def test_shared_balance_and_lots(case):
    case["linhas"].append(dict(id="2", sku="0001", quantidade=4))
    case["ofertas"][0].update(multiplo=2)
    source = Scenario.model_validate(case)
    with pytest.raises(ValueError, match="Saldo"):
        validate_plan(source, [item("b", 34), item("b", 1, "2")])
    with pytest.raises(ValueError, match="lote"):
        validate_plan(source, [item("a", 5)])
    with pytest.raises(ValueError, match="Excesso"):
        validate_plan(source, [item("a", 6), item("b", 1)])
    case["linhas"][0].update(permitir_divisao=False)
    with pytest.raises(ValueError, match="Fracionamento"):
        validate_plan(Scenario.model_validate(case), [item("a", 4), item("b", 1)])


def test_age_deadline_unknown_cost_and_price_breaks(case):
    case["ofertas"][1]["validade"] = "2026-12-12"
    case["linhas"][0]["prazo_maximo_dias"] = 4
    result = simulate(Scenario.model_validate(case))["cenarios"][0]
    assert result["bloqueios"] and result["faltas"][0]["quantidade"] == 34
    case["ofertas"][0]["prazo_dias"] = 4
    case["entregas"][0]["frete_centavos"] = None
    result = simulate(Scenario.model_validate(case))["cenarios"][0]
    assert result["total_centavos"] is None and result["conhecido_centavos"] == 32400
    case["entregas"][0].update(frete_gratis_a_partir_centavos=30000,
                                desconto_a_partir_centavos=30000, desconto_centavos=500)
    assert simulate(Scenario.model_validate(case))["cenarios"][0]["total_centavos"] == 31900


def test_speed_and_budget(case):
    case["ofertas"][0]["prazo_dias"] = 2
    cheap, fast = simulate(Scenario.model_validate(case))["cenarios"]
    assert cheap["total_centavos"] == 34000
    assert fast["diferenca_centavos"] == 2400 and fast["dias_ganhos"] == 3
    case["orcamento_centavos"] = 20000
    source = Scenario.model_validate(case)
    assert simulate(source)["cenarios"][0]["faltas"][0]["quantidade"] == 14
    with pytest.raises(ValueError, match="Orçamento"):
        validate_plan(source, [item("b", 34)])


def test_cycle_adapter():
    rows = [dict(sku="0001", quantidade=8), dict(sku="0002", quantidade=5), dict(sku="0003", quantidade=3)]
    offers = [
        dict(cnpj=supplier, sku=sku, preco=price, saldo=qty, embalagem=1, frete="0.00", outros_custos=0)
        for supplier, sku, price, qty in [
            ("A", "0001", "10", 8), ("A", "0002", 8, 2),
            ("B", "0001", 11, 8), ("B", "0002", 9, 4), ("B", "0003", 7, 3),
        ]
    ]
    result = allocate(rows, offers[:-1], None)
    assert [bill["subtotal"] for bill in result["pedidos"]] == ["96.00", "27.00"]
    assert result["total"] == "123.00" and result["faltas"][0]["quantidade"] == 3
    assert allocate(rows, offers[:-1], "120")["bloqueios"]
    assert allocate(rows, offers, None)["total"] == "144.00"
    offers[0].update(embalagem=3, preco="10.00")
    assert allocate([dict(sku="0001", quantidade=3)], offers[:1], None)["total"] == "10.00"


def test_large_cycle_respects_stock_and_priority():
    rows = [dict(sku=str(i), quantidade=10**11) for i in range(20_000)]
    offers = [dict(cnpj="A", sku=str(i), preco=1, saldo=1, embalagem=1, frete=4, outros_custos=0)
              for i in range(1500)]
    result = allocate(rows, offers, None)
    assert result["busca_limitada"] and result["total"] == "1504.00"
    assert len(result["faltas"]) == 20_000
    assert result["faltas"][0]["quantidade"] == 10**11 - 1


def test_local_api(snapshot, case):
    app = FastAPI()
    app.include_router(router)
    path = "/api/compras/v1/politicas/simular"
    payload = dict(politica=POLICY, leitura=snapshot, comparar_com=dict(POLICY, seguranca_dias=0))
    with TestClient(app, base_url="http://localhost", client=("127.0.0.1", 5000)) as client:
        response = client.post(path, json=payload)
        assert response.status_code == 200 and response.json()["comparacao"]["diferenca"] == 6
        assert client.post(path, json=dict(payload, extra=True)).status_code == 422
        assert client.post(path, json=payload, headers={"Origin": "https://other.example"}).status_code == 403
        response = client.post("/api/compras/v1/cenarios/simular", json=case)
        assert response.status_code == 200 and response.json()["cenarios"][0]["total_centavos"] == 34000


def test_persisted_coverage_cycle(replenishment_app, snapshot):
    client, db, _ = replenishment_app
    base = "/api/compras/v1"
    params = dict(leitura=snapshot, politica=POLICY)
    result = client.post(base + "/politicas/simular", json=params).json()
    line = dict(sku="0001", descricao="Filtro", unidade="UN", saldo=result["disponivel"],
                alvo=result["alvo"], entrada_elegivel=result["entrada_elegivel"], simulacao=params)
    body = dict(loja_id="rr-motos", modo="cobertura", autor="Analista", linhas=[line])
    headers = {"Idempotency-Key": "cobertura-1"}
    line["alvo"] += 1
    assert client.post(base + "/ciclos", headers=headers, json=body).status_code == 422
    line["alvo"] -= 1
    response = client.post(base + "/ciclos", headers=headers, json=body)
    assert response.status_code == 201, response.text
    db.engine.dispose()
    path = base + "/ciclos/" + response.json()["id"]
    row = client.get(path).json()["linhas"][0]
    assert row["quantidade"] == 34 and row["origem"] == "cobertura"
    assert row["resultado_cobertura"]["alvo"] == 56
    assert row["simulacao"]["leitura"]["entradas"][0]["id"] == "aberto"
