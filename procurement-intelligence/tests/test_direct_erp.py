from contextlib import nullcontext
from datetime import UTC, datetime, timedelta
from pathlib import Path
from shutil import which
from threading import Barrier

import httpx
import pytest

from app.application import demand
from app.application import demand_commands
from app.catalog import direct_erp, monthly_erp
from app.catalog.monthly_erp import SaleMovement, cci_movement
from app.catalog.stock_erp import ERPUnavailable
from app.config import Settings
from tests.test_purchase_cycle import CYCLES, ok, post
from tests.test_replenishment import replenishment_app


def test_adaptive_erp_history(replenishment_app, monkeypatch):
    client, _, _ = replenishment_app
    catalog = {
        sku: {"external_id": sku, "description": f"Filtro {sku}", "stock": 0, "cci_unit": "UN",
              "synced_at": datetime.now(UTC).isoformat()}
        for sku in ("001", "002", "003", "004", "005")
    }

    def read(_settings, _store, window, _now):
        assert (window.end - window.start).days == 365
        movements = []
        for sku, days in (("001", range(1, 13)), ("002", [1, 30, 90, 180, 181]),
                          ("003", [365, 366, 0]), ("004", [1, 2])):
            for day in days:
                movement = SaleMovement(
                    f"{sku}-{day}", sku, window.end - timedelta(days=day),
                    "CX" if sku == "004" and day == 2 else "UN", 31, False, 1,
                )
                movements.extend([movement, movement])
        return catalog, movements

    monkeypatch.setattr(demand, "read_direct", read)
    body = {"loja_id": "rr-motos", "autor": "Comprador", "modo": "erp_automatico",
            "janela_dias": 365, "cobertura_dias": 30, "prazo_dias": 0, "seguranca_dias": 0}
    headers = {"Idempotency-Key": "adaptativa"}
    result = ok(client.post(CYCLES + "/analisar", json=body, headers=headers))
    high, medium, low, mixed, empty = sorted(result["linhas"], key=lambda row: row["sku"])
    assert high["vendas_periodo"] == 360 and high["alvo"] == 120
    assert low["vendas_periodo"] == 30 and low["alvo"] == 3
    assert medium["vendas_periodo"] == 120
    assert medium["consumo_medio"] == pytest.approx(0.4 * 2 + 0.35 * 0.5 + 0.25 / 3)
    assert medium["alvo"] == 32
    assert medium["resultado_cobertura"]["adaptativa"]["vendas_365"] == 150
    assert [row["resultado_cobertura"]["adaptativa"]["janela_dias"] for row in (high, medium, low)] == [90, 180, 365]
    assert all(row["bloqueio_plano"] and not row["quantidade"] for row in (mixed, empty))
    assert ok(client.post(CYCLES + "/analisar", json=body, headers=headers))["id"] == result["id"]
    assert client.post(CYCLES + "/analisar", json={**body, "mes": "2026-01"}, headers=headers).status_code == 422


@pytest.mark.parametrize("loja,sku", [("rr-motos", "001"), ("rr-autopecas", "TP-001")])
def test_direct_analysis_uses_current_stock_and_sales(replenishment_app, monkeypatch, loja, sku):
    client, _, _ = replenishment_app
    monkeypatch.setattr(demand, "source_client", lambda *_: pytest.fail("Fonte sincronizada chamada"))
    if loja == "rr-motos":
        def snapshot(settings, window):
            sold_on = (window.end.date() - timedelta(days=1)).isoformat()
            return {
                "products": [{"external_id": "001", "description": "Filtro", "stock": 2, "units": ["UN"],
                              "ean": "4006381333931", "reference": "REF-A"},
                             {"external_id": "002", "description": "Sem unidade", "stock": 0, "units": []}],
                "sales": [{"item_external_id": "1", "sale_number": "1", "product_external_id": "001",
                           "sold_at": sold_on, "sold_time": "10:30:00", "unit": "UN", "quantity": 10}],
            }
        monkeypatch.setattr(direct_erp, "cci_snapshot", snapshot)
    else:
        monkeypatch.setattr(direct_erp, "direct_tagplus_token", lambda *_: "teste")
        def tagplus(request):
            assert request.headers["Authorization"] == "Bearer teste"
            assert request.headers["X-Api-Version"] == "2.0"
            if request.url.path == "/produtos":
                return httpx.Response(200, json=[{"id": "1", "codigo": sku, "descricao": "Filtro",
                                                 "unidade_entrada": "UN", "unidade_saida": "UN",
                                                 "taxa_conversao_saida": 1, "estoque": {"qtd_revenda": 2}}])
            assert request.url.path == "/vendas"
            if request.url.params["page"] != "1":
                return httpx.Response(200, json=[])
            yesterday = (datetime.now(demand.BAHIA) - timedelta(days=1)).date().isoformat()
            return httpx.Response(200, json=[{
                "id": "1", "status": "Confirmada", "data_confirmacao": f"{yesterday} 10:30:00",
                "itens": [{"id": "1", "produto": {"id": "1"}, "unidade_saida": "UN", "quantidade": 10}],
            }])
        monkeypatch.setattr(direct_erp, "tagplus_client",
                            lambda: httpx.Client(base_url="https://api.tagplus.com.br", transport=httpx.MockTransport(tagplus)))
    response = client.post("/api/compras/v1/ciclos/analisar", headers={"Idempotency-Key": "direto"},
                           json={"loja_id": loja, "autor": "Comprador", "modo": "erp_direto", "prazo_dias": 0,
                                 "seguranca_dias": 0})
    assert response.status_code == 201, response.text
    result = response.json()
    assert result["modo_analise"] == "erp_direto"
    assert result["proveniencia"]["origem"].startswith("erp-direto:")
    line = next(line for line in result["linhas"] if line["sku"] == sku)
    assert (line["saldo"], line["vendas_periodo"], line["quantidade"]) == (2, 10, 8)
    if loja == "rr-motos":
        assert (line["ean"], line["referencia"]) == ("4006381333931", "REF-A")
        pending = next(line for line in result["linhas"] if line["sku"] == "002")
        assert pending["quantidade"] == 0 and pending["bloqueio_plano"]


def test_direct_tagplus_rejects_expired_token_and_divergent_stock():
    now = datetime.now(UTC)
    settings = Settings(tagplus_access_token="teste", tagplus_token_expires_at=(now - timedelta(seconds=1)).isoformat())
    with pytest.raises(ERPUnavailable, match="vencido"):
        direct_erp.direct_tagplus_token(settings, now)
    assert direct_erp.tagplus_stock({"qtd_revenda": 4, "estoque": {"qtd_revenda": 3}}) is None
    assert direct_erp.tagplus_stock({"quantidade": 4}) is None
    assert direct_erp.tagplus_purchase_unit({"unidade_entrada": "CX", "unidade_saida": "UN"}) is None
    assert direct_erp.tagplus_purchase_unit({"unidade_entrada": "UN", "unidade_saida": "UN", "taxa_conversao_saida": 12}) is None
    assert direct_erp.tagplus_purchase_unit({"unidade_entrada": "UN", "unidade_saida": "UN", "unidade": "CX"}) is None


def test_existing_tagplus_connection_only_provides_token(monkeypatch):
    now = datetime.now(UTC)
    settings = Settings(tagplus_credential_source_env_file=Path("credentials.env"))
    monkeypatch.setattr(direct_erp, "source_client", lambda path: nullcontext(path))
    monkeypatch.setattr(direct_erp, "resolve_store", lambda client, store: "account")
    monkeypatch.setattr(direct_erp, "tagplus_token", lambda client, store, timestamp: "token-test")
    monkeypatch.setattr(direct_erp, "tagplus_client", lambda: nullcontext("direct-api"))
    monkeypatch.setattr(direct_erp, "tagplus_sales", lambda client, token, window: [(client, token)])
    monkeypatch.setattr(direct_erp, "read_tagplus_products",
                        lambda client, token, observed_at: {"product": (client, token)})
    window = direct_erp.MonthWindow("teste", now - timedelta(days=1), now, False)
    catalog, sales = direct_erp.read_direct(settings, demand.STORES["rr-autopecas"], window, now)
    assert catalog == {"product": ("direct-api", "token-test")}
    assert sales == [("direct-api", "token-test")]


@pytest.mark.parametrize("changed", [False, True])
def test_direct_tagplus_overlaps_catalog_with_two_sequential_sales_reads(monkeypatch, changed):
    now = datetime.now(UTC)
    window = direct_erp.MonthWindow("teste", now - timedelta(days=1), now, False)
    overlap = Barrier(2, timeout=5)
    catalogue_clients = []
    sales_clients = []

    def products(client, token, observed_at):
        catalogue_clients.append(client)
        overlap.wait()
        return {"001": {"synced_at": observed_at}}

    def sales(client, token, requested_window):
        assert requested_window is window
        sales_clients.append(client)
        first = len(sales_clients) == 1
        if first:
            overlap.wait()
        return [SaleMovement("sale-1", "001", window.start, "UN", 2 if changed and not first else 1, False)]

    monkeypatch.setattr(direct_erp, "tagplus_client", lambda: nullcontext(object()))
    monkeypatch.setattr(direct_erp, "read_tagplus_products", products)
    monkeypatch.setattr(monthly_erp, "read_tagplus_sales", sales)
    settings = Settings(tagplus_access_token="teste")
    store = demand.STORES["rr-autopecas"]
    if changed:
        with pytest.raises(ERPUnavailable, match="mudaram durante a leitura"):
            direct_erp.read_direct(settings, store, window, now)
    else:
        catalog, movements = direct_erp.read_direct(settings, store, window, now)
        assert catalog == {"001": {"synced_at": now.isoformat()}}
        assert len(movements) == 1 and movements[0].quantity == 1
    assert len(catalogue_clients) == 1 and len(sales_clients) == 2
    assert sales_clients[0] is sales_clients[1] and sales_clients[0] is not catalogue_clients[0]


def test_cci_without_environment_reports_configuration_error():
    with pytest.raises(ERPUnavailable, match="Configure o conector CCI"):
        direct_erp.cci_snapshot(Settings(cci_connector_dir=Path("nonexistent")), None)


def test_http_direct_applies_store_policy_before_erp(replenishment_app, monkeypatch):
    client, _, _ = replenishment_app
    policy = {"marcas_permitidas": ["Marca A"], "orcamento_centavos": 5000,
              "permitir_compra_parcial": False, "prazo_padrao_dias": 8, "janela_vendas_dias": 60,
              "cobertura_desejada_dias": 25, "estoque_seguranca_dias": 3}
    monkeypatch.setattr(demand_commands, "get_active_policy", lambda *_: {"parametros": policy})
    seen = []
    def read(payload, settings):
        seen.append(payload)
        return [], {}, []
    monkeypatch.setattr(demand, "read_erp", read)
    body = {"loja_id": "rr-motos", "autor": "Comprador", "modo": "erp_direto",
            "orcamento": "100", "permitir_compra_parcial": True}
    headers = {"Idempotency-Key": "direct-policy"}
    blocked = client.post("/api/compras/v1/ciclos/analisar", json=body, headers=headers)
    assert blocked.status_code >= 400 and not seen
    policy["marcas_permitidas"] = []
    saved = client.post("/api/compras/v1/ciclos/analisar", json=body, headers=headers)
    assert saved.status_code == 201, saved.text
    assert (seen[0].orcamento, seen[0].permitir_compra_parcial, seen[0].prazo_dias) == (50, False, 8)
    assert (seen[0].janela_dias, seen[0].cobertura_dias, seen[0].seguranca_dias) == (60, 25, 3)
    replay = client.post("/api/compras/v1/ciclos/analisar", json=body, headers=headers)
    assert replay.json()["id"] == saved.json()["id"] and len(seen) == 1
    different = client.post("/api/compras/v1/ciclos/analisar", json={**body, "prazo_dias": 0}, headers=headers)
    assert different.status_code == 409 and len(seen) == 1


def test_automatic_cci_uses_synchronized_source_with_store_policy(replenishment_app, monkeypatch):
    client, _, _ = replenishment_app
    source = Path("estoque-operator.env")
    monkeypatch.setattr(client.app.state.settings, "erp_source_env_file", source)
    latest = datetime.now(UTC)
    opened = []

    def source_client(path):
        opened.append(path)
        return nullcontext("synchronized")

    def sales(client, store_id, window):
        assert (client, store_id) == ("synchronized", "store-cci")
        assert (window.end.date() - window.start.date()).days == 60
        return [SaleMovement(f"venda-{sku}", sku, window.start + timedelta(days=1), "UN", 60, False) for sku in ("001", "002")]

    monkeypatch.setattr(demand, "source_client", source_client)
    monkeypatch.setattr(demand, "resolve_store", lambda *_: "store-cci")
    monkeypatch.setattr(demand, "current_catalog", lambda *_: {
        sku: {"external_id": sku, "description": f"Filtro {sku}", "stock": 2, "cci_unit": "UN",
              "synced_at": updated.isoformat()}
        for sku, updated in (("001", latest), ("002", latest - timedelta(days=3)))
    })
    monkeypatch.setattr(demand, "cci_sales", sales)
    monkeypatch.setattr(demand, "read_direct", lambda *_: pytest.fail("Conector direto sem configuração"))
    policy = {"marcas_permitidas": [], "orcamento_centavos": 5000, "permitir_compra_parcial": False,
              "prazo_padrao_dias": 8, "janela_vendas_dias": 60, "cobertura_desejada_dias": 25,
              "estoque_seguranca_dias": 3}
    monkeypatch.setattr(demand_commands, "get_active_policy", lambda *_: {"parametros": policy})
    path = "/api/compras/v1/ciclos/analisar"
    body = {"loja_id": "rr-motos", "autor": "Comprador", "modo": "erp_automatico"}
    headers = {"Idempotency-Key": "automatic-synchronized"}
    response = client.post(path, json=body, headers=headers)
    assert response.status_code == 201, response.text
    result = response.json()
    assert result["modo_analise"] == "erp_sincronizado"
    assert result["proveniencia"]["origem"] == "estoque-operator:cci"
    assert any("A análise usa o Estoque Operator" in warning for warning in result["avisos"])
    assert (result["filtros"]["janela_dias"], result["filtros"]["cobertura_dias"],
            result["filtros"]["prazo_dias"], result["filtros"]["seguranca_dias"]) == (60, 25, 8, 3)
    active, stale = sorted(result["linhas"], key=lambda row: row["sku"])
    assert active["origem"] == "erp:cci:001" and active["quantidade"] > 0
    assert stale["quantidade"] == 0 and stale["bloqueio_plano"]
    assert "desatualizada" in stale["motivo_sugestao"]
    assert client.post(path, json=body, headers=headers).json()["id"] == result["id"]
    assert opened == [source]


@pytest.mark.parametrize("mode, configured", [("erp_direto", False), ("erp_automatico", True)])
def test_synchronized_source_does_not_hide_direct_failure(monkeypatch, mode, configured):
    settings = Settings(erp_source_env_file=Path("estoque-operator.env"))
    if configured:
        settings.cci_connector_dir = Path("cci")
        settings.cci_env_file = Path("cci.env")

    def unavailable(*_):
        raise ERPUnavailable("Falha de leitura direta do CCI")

    monkeypatch.setattr(demand, "read_direct", unavailable)
    monkeypatch.setattr(demand, "source_client", lambda *_: pytest.fail("Fonte sincronizada chamada"))
    payload = demand.AnalyzeDemandInput(loja_id="rr-motos", autor="Comprador", modo=mode)
    with pytest.raises(ERPUnavailable, match="Falha de leitura direta do CCI"):
        demand.read_erp(payload, settings)


def test_automatic_cci_keeps_unidentified_sales_in_a_non_exportable_draft(replenishment_app, monkeypatch):
    client, _, _ = replenishment_app
    monkeypatch.setattr(client.app.state.settings, "erp_source_env_file", Path("estoque-operator.env"))
    monkeypatch.setattr(demand, "source_client", lambda _: nullcontext("synchronized"))
    monkeypatch.setattr(demand, "resolve_store", lambda *_: "store-cci")
    catalog = {
        sku: {"external_id": sku, "description": f"Filtro {sku}", "stock": 2, "cci_unit": "UN",
              "synced_at": datetime.now(UTC).isoformat()}
        for sku in ("001", "002")
    }
    corrected = False

    def sales(window):
        date = window.start.date().isoformat()
        rows = [
            {"item_external_id": "valida", "product_external_id": "001"},
            {"item_external_id": "quantidade-invalida", "product_external_id": "002", "quantity": "1.5"},
            {"item_external_id": "cancelada", "sale_cancelled": True},
            {"item_external_id": "devolvida", "full_return": True, "return_quantity": 10},
        ]
        if not corrected:
            rows.extend([{"item_external_id": "sem-codigo", "description": "Desconto no total da vendagem"},
                         {"item_external_id": "codigo-vazio", "product_external_id": " "}])
        return [cci_movement({"sold_at": date, "sold_time": "10:00:00", "quantity": 10, "unit": "UN", **row}, window)
                for row in rows]

    monkeypatch.setattr(demand, "current_catalog", lambda *_: catalog)
    monkeypatch.setattr(demand, "cci_sales", lambda _client, _store, window: sales(window))
    monkeypatch.setattr(demand, "read_direct", lambda _settings, _store, window, _now: (catalog, sales(window)))
    path = CYCLES + "/analisar"
    body = {"loja_id": "rr-motos", "autor": "Comprador", "modo": "erp_automatico"}
    for mode in ("erp", "erp_direto"):
        strict = client.post(path, json={**body, "modo": mode}, headers={"Idempotency-Key": mode})
        assert strict.status_code == 503
    assert ok(client.get(CYCLES)) == []

    headers = {"Idempotency-Key": "automatic-preliminary"}
    draft = ok(client.post(path, json=body, headers=headers))
    assert draft["proveniencia"]["vendas_sem_produto_identificado"] == 2
    assert any("Lista preliminar" in warning for warning in draft["avisos"])
    active, blocked = sorted(draft["linhas"], key=lambda row: row["sku"])
    assert active["quantidade"] > 0
    assert blocked["bloqueio_plano"] and blocked["quantidade"] == 0
    draft = ok(post(client, draft, "linhas/ajustar", motivo="Revisão", linhas=[{"sku": "001", "quantidade": 3}]))
    draft_path = f"{CYCLES}/{draft['id']}"
    assert ok(client.get(draft_path))["proveniencia"]["vendas_sem_produto_identificado"] == 2
    assert ok(client.post(path, json=body, headers=headers))["id"] == draft["id"]
    assert post(client, draft, "congelar").status_code == 409
    for kind in ("cotacao", "modelo", "interna", "pedido"):
        export = client.get(f"{draft_path}/arquivos/{kind}")
        assert export.status_code == 409 and "lista é preliminar" in export.json()["detail"]
    history = ok(client.get(f"{draft_path}/historico"))
    assert len(history) == 2
    assert all(revision["estado"]["proveniencia"]["vendas_sem_produto_identificado"] == 2 for revision in history)

    corrected = True
    clean = ok(client.post(path, json=body, headers={"Idempotency-Key": "automatic-corrected"}))
    assert "vendas_sem_produto_identificado" not in clean["proveniencia"]
    assert client.get(f"{CYCLES}/{clean['id']}/arquivos/cotacao").status_code == 200
    assert ok(post(client, clean, "congelar"))["reposicao_id"]
    assert post(client, draft, "congelar").status_code == 409


def test_automatic_cci_estimates_without_units_but_requires_them_for_quotation(replenishment_app, monkeypatch):
    client, _, _ = replenishment_app
    monkeypatch.setattr(client.app.state.settings, "erp_source_env_file", Path("estoque-operator.env"))
    monkeypatch.setattr(demand, "source_client", lambda _: nullcontext("synchronized"))
    monkeypatch.setattr(demand, "resolve_store", lambda *_: "store-cci")
    catalog = {
        sku: {"external_id": sku, "description": f"Filtro {sku}", "stock": 2, "cci_unit": unit,
              "synced_at": datetime.now(UTC).isoformat()}
        for sku, unit in (("001", None), ("002", "UN"), ("003", "UN"))
    }

    def sales(_client, _store, window):
        date = window.start.date().isoformat()
        rows = [
            {"item_external_id": "001-a", "product_external_id": "001"},
            {"item_external_id": "001-b", "product_external_id": "001", "unit": None},
            {"item_external_id": "002-a", "product_external_id": "002", "unit": "CX"},
            {"item_external_id": "002-b", "product_external_id": "002"},
            {"item_external_id": "003-a", "product_external_id": "003", "description": "Desconto no Total da Venda N 12998"},
            {"item_external_id": "desconto", "description": "Desconto no Total da Venda Nº 12998", "quantity": -3},
        ]
        return [cci_movement({"sold_at": date, "sold_time": "10:00:00", "quantity": 10, "unit": "UN", **row}, window)
                for row in rows]

    monkeypatch.setattr(demand, "current_catalog", lambda *_: catalog)
    monkeypatch.setattr(demand, "cci_sales", sales)
    body = {"loja_id": "rr-motos", "autor": "Comprador", "modo": "erp_automatico",
            "cobertura_dias": 30, "prazo_dias": 0, "seguranca_dias": 0}
    path = CYCLES + "/analisar"
    strict = client.post(path, json={**body, "modo": "erp"}, headers={"Idempotency-Key": "strict-discount"})
    assert strict.status_code == 503
    result = ok(client.post(path, json=body, headers={"Idempotency-Key": "automatic-no-units"}))
    assert result["proveniencia"]["linhas_desconto_excluidas"] == 1
    assert "vendas_sem_produto_identificado" not in result["proveniencia"]
    a, b, c = sorted(result["linhas"], key=lambda row: row["sku"])
    assert (a["unidade"], a["vendas_periodo"], a["quantidade"]) == ("?", 20, 18)
    assert (b["unidade"], b["vendas_periodo"], b["quantidade"]) == ("UN", 20, 18)
    assert all(row["unidade_demanda_nao_validada"] and not row.get("bloqueio_plano") for row in (a, b))
    assert c["vendas_periodo"] == 10 and c["quantidade"] == 8 and not c.get("unidade_demanda_nao_validada")
    result_path = f"{CYCLES}/{result['id']}"
    assert client.get(f"{result_path}/arquivos/interna").status_code == 200
    for kind in ("cotacao", "modelo", "pedido"):
        assert client.get(f"{result_path}/arquivos/{kind}").status_code == 409
    assert post(client, result, "congelar").status_code == 409
    revised = ok(post(client, result, "linhas/ajustar", motivo="Confirmação das quantidades", linhas=[
        {"sku": "001", "quantidade": 11}, {"sku": "002", "excluida": True},
    ]))
    assert next(row for row in revised["linhas"] if row["sku"] == "001")["quantidade"] == 11
    assert post(client, revised, "congelar").status_code == 409
    ready = ok(post(client, revised, "linhas/ajustar", motivo="Cotar apenas unidades confirmadas", linhas=[
        {"sku": "001", "excluida": True},
    ]))
    assert client.get(f"{result_path}/arquivos/cotacao").status_code == 200
    assert ok(post(client, ready, "congelar"))["reposicao_id"]


@pytest.mark.parametrize("credential", ["linked", "dedicated-token", "dedicated-file"])
def test_automatic_tagplus_estimates_with_synced_stock_and_live_sales(replenishment_app, monkeypatch, credential):
    client, _, _ = replenishment_app
    settings = client.app.state.settings
    catalog_source = Path("estoque-operator.env")
    credential_source = Path("tagplus.env")
    monkeypatch.setattr(settings, "erp_source_env_file", catalog_source)
    if credential == "dedicated-token":
        monkeypatch.setattr(settings, "tagplus_access_token", "dedicated-token")
    if credential == "dedicated-file":
        monkeypatch.setattr(settings, "tagplus_credential_source_env_file", credential_source)
    catalog_reads, token_reads = [], []

    def stock(client, store, store_id, *, fields):
        assert (client, store.provider, store_id) == (catalog_source, "tagplus", "store-tagplus")
        assert "ativo:raw_data->ativo" in fields
        catalog_reads.append(client)
        return {
            sku: {"external_id": sku, "tagplus_code": f"TP-{sku}", "description": f"Filtro {sku}",
                  "stock": 2, "tagplus_unit": unit, "ativo": active,
                  "synced_at": (datetime.now(UTC) - timedelta(days=days)).isoformat()}
            for sku, unit, active, days in (("001", None, True, 0), ("002", "UN", True, 3), ("003", "UN", False, 0),
                                            ("004", "UN", True, 0))
        }

    def token(source, store_id, _now):
        assert store_id == "store-tagplus"
        token_reads.append(source)
        return "dedicated-file" if source == credential_source else "linked"

    def sales(client, access_token, window):
        assert client == "direct-sales-api" and access_token == credential
        return [SaleMovement(f"mov-{sku}", sku, window.start, unit, 10, False)
                for sku, unit in (("001", None), ("002", "UN"), ("003", "UN"), ("004", "UN"))]

    for module in (demand, direct_erp):
        monkeypatch.setattr(module, "source_client", lambda path: nullcontext(path))
        monkeypatch.setattr(module, "resolve_store", lambda *_: "store-tagplus")
        monkeypatch.setattr(module, "tagplus_token", token)
    monkeypatch.setattr(demand, "current_catalog", stock)
    monkeypatch.setattr(demand, "tagplus_client", lambda: nullcontext("direct-sales-api"))
    monkeypatch.setattr(demand, "tagplus_sales", sales)
    monkeypatch.setattr(demand, "read_direct", lambda *_: pytest.fail("Catálogo TagPlus direto chamado no modo automático"))

    result = ok(client.post(CYCLES + "/analisar", json={
        "loja_id": "rr-autopecas", "autor": "Comprador", "modo": "erp_automatico",
        "cobertura_dias": 30, "prazo_dias": 0, "seguranca_dias": 0,
    }, headers={"Idempotency-Key": "automatic-tagplus"}))
    assert result["modo_analise"] == "erp_sincronizado"
    assert result["proveniencia"]["origem"] == "estoque-operator:tagplus"
    assert result["proveniencia"]["origem_vendas"] == "erp-direto:tagplus"
    assert catalog_reads == [catalog_source]
    assert token_reads == {"linked": [catalog_source], "dedicated-token": [], "dedicated-file": [credential_source]}[credential]
    a, stale, inactive, valid = sorted(result["linhas"], key=lambda row: row["sku"])
    assert (a["sku"], a["unidade"], a["vendas_periodo"], a["quantidade"]) == ("TP-001", "?", 10, 8)
    assert a["unidade_demanda_nao_validada"] and not a.get("bloqueio_plano")
    assert stale["bloqueio_plano"] and "desatualizada" in stale["motivo_sugestao"]
    assert inactive["bloqueio_plano"] and "inativo" in inactive["motivo_sugestao"]
    assert valid["quantidade"] == 8 and not valid.get("unidade_demanda_nao_validada")
    assert post(client, result, "congelar").status_code == 409
    assert client.get(f"{CYCLES}/{result['id']}/arquivos/interna").status_code == 200


def test_tagplus_automatic_does_not_apply_cci_discounts(monkeypatch):
    settings = Settings(tagplus_access_token="teste")
    payload = demand.AnalyzeDemandInput(loja_id="rr-autopecas", autor="Comprador", modo="erp_automatico")

    def read(_settings, _store, window, _now):
        return {}, [SaleMovement("missing-product", None, window.start, None, 1, False, non_product_discount=True)]

    monkeypatch.setattr(demand, "read_direct", read)
    _, provenance, _ = demand.read_erp(payload, settings)
    assert provenance["vendas_sem_produto_identificado"] == 1
    assert "linhas_desconto_excluidas" not in provenance


@pytest.mark.skipif(which("node") is None, reason="O bridge CCI usa Node.js")
def test_cci_bridge_uses_read_only_transaction(tmp_path):
    dist = tmp_path / "dist"
    dist.mkdir()
    dependency = tmp_path / "node_modules" / "node-firebird"
    dependency.mkdir(parents=True)
    (dependency / "index.js").write_text("exports.ISOLATION_REPEATABLE_READ = 'snapshot';", encoding="utf-8")
    (dist / "config.js").write_text(
        "exports.loadEnvFile = () => {}; exports.loadFirebirdConfig = () => ({});", encoding="utf-8"
    )
    (dist / "sales.js").write_text(
        "exports.normalizeSale = () => ({itemExternalId:'1', productExternalId:'001', soldAt:'2026-12-01'});",
        encoding="utf-8",
    )
    (dist / "firebird.js").write_text("""
exports.assertReadOnlySelect = sql => {if (!sql.startsWith('SELECT')) throw new Error('SQL');};
exports.connectToFirebird = async () => ({
  detachAsync: async () => {},
  withTransaction: async (callback, config) => {
    if (config.readOnly !== true || config.isolation !== 'snapshot') throw new Error('transaction');
    return callback({queryAsync: async (sql, args) => {
      if (sql.includes('RDB$RELATION_FIELDS')) return [{RELACAO:'CADASTRODESCRICAO ', CAMPO:'UNIDADE '}];
      if (sql.includes('FROM CADASTRODESCRICAO')) {
        if (!['CODIGO', 'UNIDADE', 'CODIGOBARRAS', 'REFERENCIA'].every(field => sql.includes(field))) throw new Error('projecao');
                return [{CODIGO:'001', DESCRICAO:'Filtro', ESTOQUE:2, UNIDADE:'UN',
                         CODIGOBARRAS:'7891234567895', REFERENCIA:'REF-A'}];
      }
      if (args.join(',') !== '2026-12-01,2026-12-02') throw new Error('janela');
      return [{QUANT:10}];
    }});
  }
});
""", encoding="utf-8")
    env_file = tmp_path / ".env"
    env_file.touch()
    start = datetime(2026, 12, 1, tzinfo=UTC)
    snapshot = direct_erp.cci_snapshot(
        Settings(cci_connector_dir=tmp_path, cci_env_file=env_file),
        direct_erp.MonthWindow("teste", start, start + timedelta(days=1), False),
    )
    assert snapshot["products"][0]["units"] == ["UN"]
    assert snapshot["products"][0]["external_id"] == snapshot["sales"][0]["product_external_id"] == "001"
    assert snapshot["products"][0]["ean"] == "7891234567895"
    assert snapshot["products"][0]["reference"] == "REF-A"
    assert snapshot["sales"][0]["quantity"] == 10
