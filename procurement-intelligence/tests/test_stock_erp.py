"""Exercita a API local de ERP sem credenciais ou serviços reais."""
import csv
import io
from copy import deepcopy
from datetime import UTC, datetime

import httpx
import pytest
from fastapi.testclient import TestClient

from app.api import stock_replenishment_routes
from app.catalog import stock_erp
from app.config import Settings
from app.ingestion import stock_tables
from app.main import create_app

PATH = "/api/estoque/erp"
MOTOS = "11111111-1111-4111-8111-111111111111"
AUTO = "22222222-2222-4222-8222-222222222222"
OTHER = "33333333-3333-4333-8333-333333333333"
OLD = "2024-01-01T10:00:00+00:00"


@pytest.fixture
def client(tmp_path):
    app = create_app(Settings(data_dir=tmp_path))
    with TestClient(app, base_url="http://127.0.0.1:8000", client=("127.0.0.1", 49153)) as connection:
        yield connection


def mock_source(monkeypatch, handler):
    monkeypatch.setattr(
        stock_replenishment_routes,
        "source_client",
        lambda _: httpx.Client(base_url="https://supabase.example/rest/v1/", transport=httpx.MockTransport(handler)),
    )


def counted_response(request, rows, total=None):
    assert request.headers["Prefer"] == "count=exact"
    count = len(rows) if total is None else total
    covered = f"0-{len(rows) - 1}" if rows else "*"
    return httpx.Response(200, json=rows, headers={"Content-Range": f"{covered}/{count}"})


def product_row(store_id, provider, index, *, timestamp=OLD, unit="UN", code=None, stock=3, suggested=5):
    product_id = f"product-{index}"
    return {
        "id": f"row-{index}", "store_id": store_id, "provider": provider, "product_id": product_id,
        "external_id": f"00{index}", "description": "Cabo de vela; Uno", "current_stock": stock,
        "suggested_quantity": suggested, "calculated_at": timestamp,
        "erp_products": {
            "id": product_id, "store_id": store_id, "provider": provider, "external_id": f"00{index}",
            "cci_unit": unit if provider == "cci" else None, "tagplus_unit": unit if provider == "tagplus" else None,
            "tagplus_code": code, "cost_price": "11.30", "synced_at": timestamp,
        },
    }


@pytest.mark.parametrize(("alias", "store_id", "provider", "name", "sku", "balance"), [
    ("rr-motos", MOTOS, "cci", "Loja CCI", "001", 0),
    ("rr-autopecas", AUTO, "tagplus", "R&R Autopeças", "000-77", -1.5),
])
def test_stock_listing_reads_a_scoped_page_without_recommendations(client, monkeypatch, alias, store_id,
                                                                  provider, name, sku, balance):
    def handle(request):
        assert request.method == "GET"
        params = request.url.params
        if request.url.path.endswith("/stores"):
            return counted_response(request, [{"id": store_id, "name": name, "provider": provider}])
        assert request.url.path.endswith("/erp_products")
        assert (params["store_id"], params["provider"], params["order"]) == (f"eq.{store_id}", f"eq.{provider}", "id.asc")
        assert (params["limit"], params["offset"]) == ("50", "50")
        assert "cost_price" not in params["select"]
        item = product_row(store_id, provider, 1, code="000-77")["erp_products"]
        return counted_response(request, [{**item, "description": "Filtro", "stock": str(balance)}], total=51)

    monkeypatch.setattr(stock_erp, "source_client", lambda _: httpx.Client(
        base_url="https://supabase.example/rest/v1/", transport=httpx.MockTransport(handle),
    ))
    response = client.get("/api/compras/v1/estoque", params={"loja_id": alias, "pagina": 2})
    assert response.status_code == 200, response.text
    assert response.headers["cache-control"] == "private, no-store"
    assert response.json() == {
        "loja_id": alias, "erp": provider, "pagina": 2, "tem_proxima": False, "limite_paginas": False,
        "itens": [{"codigo": sku, "descricao": "Filtro", "quantidade": balance,
                   "unidade": "UN", "sincronizado_em": OLD}],
    }


@pytest.mark.parametrize("failure", ["escopo", "pagina incompleta", "ordem"])
def test_stock_listing_rejects_unverified_pages(client, monkeypatch, failure):
    def handle(request):
        if request.url.path.endswith("/stores"):
            return counted_response(request, [{"id": MOTOS, "name": "Loja CCI", "provider": "cci"}])
        item = product_row(MOTOS, "cci", 1)["erp_products"]
        if failure == "escopo":
            return counted_response(request, [{**item, "store_id": OTHER}])
        if failure == "ordem":
            return counted_response(request, [item, item])
        return counted_response(request, [item], total=2)

    monkeypatch.setattr(stock_erp, "source_client", lambda _: httpx.Client(
        base_url="https://supabase.example/rest/v1/", transport=httpx.MockTransport(handle),
    ))
    path = "/api/compras/v1/estoque"
    response = client.get(path, params={"loja_id": "rr-motos"})
    assert response.status_code == 503
    assert "itens" not in response.json()
    assert client.get(path, params={"loja_id": "loja-invalida"}).status_code == 422
    assert client.get(path, params={"loja_id": "rr-motos", "pagina": 1001}).status_code == 422


def test_store_list_only_queries_the_two_configured_names_and_providers(client, monkeypatch):
    queries = []

    def handle(request):
        assert request.method == "GET" and request.url.path.endswith("/stores")
        params = request.url.params
        queries.append((params.get("or") or params.get("name"), params["provider"]))
        if params["provider"] == "eq.cci":
            return counted_response(request, [{"id": MOTOS, "name": "Loja CCI", "provider": "cci"}])
        return counted_response(request, [{"id": AUTO, "name": "R&R Autopeças", "provider": "tagplus"}], total=2)

    mock_source(monkeypatch, handle)
    response = client.get(f"{PATH}/lojas")
    assert response.status_code == 200
    assert response.headers["cache-control"] == "no-store"
    assert response.json()["lojas"] == [
        {"id": "rr-motos", "nome": "R&R Motos", "provider": "cci", "disponivel": True},
        {"id": "rr-autopecas", "nome": "R&R Autopeças", "provider": "tagplus", "disponivel": False},
    ]
    assert MOTOS not in response.text and OTHER not in response.text
    assert queries == [("(name.ilike.R&R Motos,name.ilike.Loja CCI)", "eq.cci"), ("ilike.R&R Autopeças", "eq.tagplus")]
    assert client.get(f"{PATH}/{OTHER}/estoque").status_code == 404
    assert len(queries) == 2


@pytest.mark.parametrize(("alias", "store_id", "provider", "name", "sku"), [
    ("rr-motos", MOTOS, "cci", "R&R Motos", "001"),
    ("rr-autopecas", AUTO, "tagplus", "R&R Autopeças", "000-77"),
])
def test_scoped_erp_export_feeds_existing_requisition_pipeline(client, monkeypatch, alias, store_id, provider, name, sku):
    row = product_row(store_id, provider, 1, code="000-77")
    unscoped = product_row(store_id, provider, 2, code="000-78")
    unscoped["erp_products"]["store_id"] = OTHER
    ununit = product_row(store_id, provider, 3, unit=None, code="000-79")
    fractional = product_row(store_id, provider, 4, stock="2.5", code="000-80")

    def handle(request):
        assert request.method == "GET"
        params = request.url.params
        if request.url.path.endswith("/stores"):
            assert params["provider"] == f"eq.{provider}"
            if provider == "cci":
                assert params["or"] == "(name.ilike.R&R Motos,name.ilike.Loja CCI)"
            else:
                assert params["name"] == f"ilike.{name}"
            return counted_response(request, [{"id": store_id, "name": name, "provider": provider}])
        assert request.url.path.endswith("/restock_recommendations")
        assert (params["store_id"], params["provider"], params["suggested_quantity"]) == (
            f"eq.{store_id}", f"eq.{provider}", "gt.0",
        )
        if params["select"] == "id,calculated_at":
            return counted_response(request, [{"id": fractional["id"], "calculated_at": OLD}], total=4)
        assert (params["erp_products.store_id"], params["erp_products.provider"]) == (f"eq.{store_id}", f"eq.{provider}")
        return httpx.Response(200, json=[row, unscoped, ununit, fractional])

    mock_source(monkeypatch, handle)
    response = client.get(f"{PATH}/{alias}/estoque")
    assert response.status_code == 200, response.text
    result = response.json()
    assert result["origem"] == {
        "loja": alias, "nome": name, "provider": provider, "arquivo": f"estoque-{alias}.csv",
        "recomendacoes": 4, "exportadas": 1, "calculated_at": OLD, "synced_at": OLD,
    }
    assert OTHER not in response.text
    for text in ("vínculo", "unidade explícita", "formato inteiro", "48 horas"):
        assert any(text in warning for warning in result["avisos"])
    table = list(csv.DictReader(io.StringIO(result["csv"]), delimiter=";"))
    assert table[0]["sku"] == sku
    assert table[0]["estoque_atual"] == "3"
    assert table[0]["estoque_alvo"] == "8"
    assert table[0]["custo_referencia"] == "11.30"
    assert table[0]["erp_external_id"] == "001"
    files = {"estoque": (result["origem"]["arquivo"], result["csv"].encode("utf-8"), "text/csv")}
    planned = client.post("/api/estoque/reposicao", files=files)
    assert planned.status_code == 200, planned.text
    assert [(item["sku"], item["quantidade"]) for item in planned.json()["pr"]["itens"]] == [(sku, 5)]


@pytest.mark.parametrize("failure", [
    "nova versão", "exclusão", "página ausente", "produto alterado", "saldo alterado", "tipo alterado",
])
def test_recommendations_keyset_keeps_distinct_dates_and_rejects_inconsistent_snapshot(client, monkeypatch, failure):
    now = datetime.now(UTC).isoformat()
    older, newer = product_row(MOTOS, "cci", 1, stock=1), product_row(MOTOS, "cci", 2, timestamp=now)
    latest_reads = 0
    changed = False
    cursors = []
    scans = 0

    def handle(request):
        nonlocal latest_reads, scans
        assert request.method == "GET"
        if request.url.path.endswith("/stores"):
            return counted_response(request, [{"id": MOTOS, "name": "R&R Motos", "provider": "cci"}])
        params = request.url.params
        if params["select"] == "id,calculated_at":
            latest_reads += 1
            after = changed and latest_reads % 2 == 0
            latest_id = "row-3" if after and failure == "nova versão" else newer["id"]
            total = 1 if after and failure == "exclusão" else 2
            return counted_response(request, [{"id": latest_id, "calculated_at": now}], total=total)
        assert "calculated_at" not in params and "offset" not in params
        assert params["limit"] == "500" and params["order"] == "id.asc"
        cursor = params.get("id")
        cursors.append(cursor)
        if cursor is None:
            scans += 1
            if changed and scans % 2 == 0:
                if failure == "produto alterado":
                    updated = deepcopy(older)
                    updated["erp_products"]["cci_unit"] = "CX"
                    return httpx.Response(200, json=[updated])
                if failure == "saldo alterado":
                    return httpx.Response(200, json=[{**older, "current_stock": 7}])
                if failure == "tipo alterado":
                    return httpx.Response(200, json=[{**older, "current_stock": True}])
            return httpx.Response(200, json=[older])
        assert cursor == f"gt.{older['id']}"
        return httpx.Response(200, json=[] if changed and failure == "página ausente" else [newer])

    mock_source(monkeypatch, handle)
    path = f"{PATH}/rr-motos/estoque"
    result = client.get(path).json()
    assert cursors == [None, f"gt.{older['id']}"] * 2
    assert result["origem"]["exportadas"] == 2
    assert [row["calculado_em"] for row in csv.DictReader(io.StringIO(result["csv"]), delimiter=";")] == [OLD, now]
    changed = True
    response = client.get(path)
    assert response.status_code == 503
    detail = response.json()["detail"]
    assert ("contagem do catálogo" if failure == "página ausente" else "atualizadas durante a leitura") in detail


def test_empty_and_duplicate_stock_are_explicit():
    store = stock_erp.STORES["rr-autopecas"]
    empty = stock_erp.stock_csv([], store, AUTO, None)
    assert empty["csv"] == ""
    assert "Sem recomendações" in empty["avisos"][0]
    rows = [
        product_row(AUTO, "tagplus", 1, code="001", unit="UND"),
        product_row(AUTO, "tagplus", 2, code="001", unit={"sigla": "PÇ"}),
    ]
    duplicate = stock_erp.stock_csv(rows, store, AUTO, datetime.fromisoformat(OLD))
    assert duplicate["csv"] == ""
    assert duplicate["origem"]["exportadas"] == 0
    assert any("duplicados" in warning for warning in duplicate["avisos"])


def test_tagplus_uses_unambiguous_business_code_and_known_unit():
    store = stock_erp.STORES["rr-autopecas"]
    known = product_row(AUTO, "tagplus", 1, code="00077", unit="unidades")
    known["erp_products"]["tagplus_code_alt"] = " 00077 "
    bad_unit = product_row(AUTO, "tagplus", 2, code="00078", unit={"sigla": "UN 012"})
    conflicting = product_row(AUTO, "tagplus", 3, code="00079", unit="caixa")
    conflicting["erp_products"]["tagplus_code_internal"] = "00080"
    invalid = product_row(AUTO, "tagplus", 4, code="00081")
    invalid["erp_products"]["tagplus_code_internal"] = "x" * 121
    result = stock_erp.stock_csv([known, bad_unit, conflicting, invalid], store, AUTO, datetime.fromisoformat(OLD))
    assert result["origem"]["exportadas"] == 1
    assert "00077;UN" in result["csv"]
    assert any("códigos comerciais divergentes" in warning for warning in result["avisos"])
    assert any("unidade explícita ausente ou não reconhecida" in warning for warning in result["avisos"])
    assert any("código comercial inválido" in warning for warning in result["avisos"])


@pytest.mark.parametrize("raw_cost", ["11.301", "11.300000000000000000000000000001"])
def test_missing_reference_cost_is_allowed_and_invalid_present_cost_is_omitted(raw_cost):
    store = stock_erp.STORES["rr-motos"]
    missing = product_row(MOTOS, "cci", 1)
    missing["erp_products"]["cost_price"] = None
    invalid = product_row(MOTOS, "cci", 2)
    invalid["erp_products"]["cost_price"] = raw_cost
    result = stock_erp.stock_csv([missing, invalid], store, MOTOS, datetime.fromisoformat(OLD))
    assert result["origem"]["exportadas"] == 1
    assert [(row["sku"], row["custo_referencia"]) for row in csv.DictReader(
        io.StringIO(result["csv"]), delimiter=";",
    )] == [("001", "")]
    assert any("custo de referência inválido" in warning for warning in result["avisos"])


def test_multiline_csv_obeys_the_same_reader_limit_as_requisition(monkeypatch):
    store = stock_erp.STORES["rr-motos"]
    row = product_row(MOTOS, "cci", 1)
    row["description"] = "Cabo de vela\r\nFiat Uno\nlado esquerdo"
    batch = datetime.fromisoformat(OLD)
    monkeypatch.setattr(stock_tables, "MAX_ROWS", 2)
    result = stock_erp.stock_csv([row], store, MOTOS, batch)
    assert result["origem"]["exportadas"] == 1
    assert "Fiat Uno\nlado esquerdo" in result["csv"]
    another = product_row(MOTOS, "cci", 2)
    with pytest.raises(stock_erp.ERPUnavailable, match="validação do planejamento"):
        stock_erp.stock_csv([row, another], store, MOTOS, batch)


def test_credentials_are_explicit_and_external_host_is_rejected(tmp_path, client):
    response = client.get(f"{PATH}/lojas")
    assert all(not store["disponivel"] for store in response.json()["lojas"])
    assert client.get(f"{PATH}/rr-motos/estoque").status_code == 503
    assert client.get(f"{PATH}/lojas", headers={"Host": "compras.example"}).status_code == 403
    settings_file = tmp_path / "erp.env"
    settings_file.write_text(
        "NEXT_PUBLIC_SUPABASE_URL='https://erp-fixture.supabase.co/'\n"
        "SUPABASE_SERVICE_ROLE_KEY=sb_secret_fixture # sample\n"
        "OTHER_VALUE='unrelated\n",
        encoding="utf-8",
    )
    assert stock_erp.source_credentials(settings_file) == ("https://erp-fixture.supabase.co", "sb_secret_fixture")
    settings_file.write_text("NEXT_PUBLIC_SUPABASE_URL=https://example.org\nSUPABASE_SERVICE_ROLE_KEY=sb_secret_fixture\n")
    with pytest.raises(stock_erp.ERPUnavailable, match="Configure o acesso"):
        stock_erp.source_credentials(settings_file)
