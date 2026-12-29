from datetime import UTC, datetime, timedelta

import pytest

from app.application import daily_lists, demand
from app.catalog.stock_erp import ERPUnavailable
from app.models.entities import DailyPurchaseList
from tests.test_purchase_cycle import CYCLES, ok, post
from tests.test_replenishment import replenishment_app


@pytest.fixture
def erp(monkeypatch):
    data = {"now": datetime(2026, 12, 17, 13, tzinfo=UTC), "sold": 10, "calls": [], "error": False}
    monkeypatch.setattr(daily_lists, "now", lambda: data["now"])
    monkeypatch.setattr("app.api.purchase_cycle_routes.now", lambda: data["now"])

    def read(payload, _settings):
        data["calls"].append((payload.loja_id, payload.janela_dias))
        if data["error"]:
            raise ERPUnavailable("Consulta indisponível")
        end = data["now"].date()
        start = end - timedelta(days=payload.janela_dias)
        return [
            demand.DemandItem(sku=sku, descricao=sku, unidade="UN", vendas=data["sold"], saldo=0, alvo=0,
                              dias_observados=payload.janela_dias)
            for sku in ("001", "002")
        ], {"origem": "erp-direto:cci", "data_corte": end.isoformat(),
            "inicio": start.isoformat(), "fim_exclusivo": end.isoformat()}, []

    monkeypatch.setattr(demand, "read_erp", read)
    return data


def analyze(client, key="lista-inicial", **kwargs):
    return ok(client.post(CYCLES + "/analisar", json={
        "loja_id": "rr-motos", "modo": "erp_automatico", "autor": "Comprador",
        "janela_dias": 30, "cobertura_dias": 30, "prazo_dias": 0, "seguranca_dias": 0, **kwargs,
    }, headers={"Idempotency-Key": key}))


def active(client, store="rr-motos"):
    return ok(client.get(CYCLES + "/lista-ativa", params={"loja_id": store}))


def test_refreshes_saved_draft_and_uses_new_sales_after_24_hours(replenishment_app, erp):
    client, db, _ = replenishment_app
    settings = client.app.state.settings
    assert active(client) is None
    daily_lists.refresh_all(db, settings)
    assert erp["calls"] == []
    old = analyze(client)
    path = CYCLES + "/" + old["id"]
    adjusted = ok(post(client, old, "linhas/ajustar", motivo="Quantidade confirmada",
                       linhas=[{"sku": "001", "quantidade": 7}]))
    assert active(client)["versao"] == adjusted["versao"]
    erp["now"] += timedelta(hours=23, minutes=59)
    erp["sold"] = 12
    daily_lists.refresh_all(db, settings)
    assert len(erp["calls"]) == 1
    erp["now"] += timedelta(minutes=1)
    daily_lists.refresh_all(db, settings)
    result = active(client)
    assert (result["id"], result["versao"]) == (old["id"], adjusted["versao"] + 1)
    assert result["proveniencia"]["fim_exclusivo"] == "2026-12-18"
    lines = {line["sku"]: line for line in result["linhas"]}
    assert (lines["001"]["vendas_periodo"], lines["001"]["quantidade"]) == (12, 7)
    assert (lines["002"]["vendas_periodo"], lines["002"]["quantidade"]) == (12, 12)
    history = ok(client.get(path + "/historico"))
    assert history[0]["estado"]["linhas"][0]["vendas_periodo"] == 10
    assert history[-1]["etapa"] == "atualizar_demanda"
    daily_lists.refresh_all(db, settings)
    assert erp["calls"] == [("rr-motos", 30), ("rr-motos", 30)]
    assert active(client, "rr-autopecas") is None


def test_failure_leaves_frozen_list_saved_then_success_creates_fresh_draft(replenishment_app, erp):
    client, db, _ = replenishment_app
    settings = client.app.state.settings
    original = analyze(client)
    path = CYCLES + "/" + original["id"]
    frozen = ok(post(client, original, "congelar"))
    erp["now"] += timedelta(days=3)
    erp["error"] = True
    daily_lists.refresh_all(db, settings)
    assert active(client)["demanda_atualizada_em"] == original["demanda_atualizada_em"]
    assert active(client)["id"] == original["id"]
    erp["error"] = False
    erp["sold"] = 15
    daily_lists.refresh_all(db, settings)
    result = active(client)
    assert result["id"] != frozen["id"]
    assert result["reposicao_id"] is None
    assert result["linhas"][0]["vendas_periodo"] == 15
    assert ok(client.get(path)) == frozen
    assert analyze(client)["id"] == original["id"]
    assert active(client)["id"] == result["id"]


def test_legacy_rolling_list_is_reused_but_fixed_month_is_excluded(replenishment_app, erp):
    client, db, _ = replenishment_app
    settings = client.app.state.settings
    original = analyze(client)
    analyze(client, key="lista-mensal", mes="2026-11")
    with db.transaction(write=True) as session:
        session.delete(session.get(DailyPurchaseList, "rr-motos"))
    assert active(client)["id"] == original["id"]
    erp["now"] = datetime.now(UTC) + timedelta(days=3)
    daily_lists.refresh_all(db, settings)
    assert active(client)["id"] == original["id"]
    assert active(client)["proveniencia"]["fim_exclusivo"] == erp["now"].date().isoformat()
