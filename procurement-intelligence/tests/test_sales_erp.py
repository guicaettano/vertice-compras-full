import json
from datetime import UTC, datetime
from pathlib import Path
from urllib.parse import parse_qs

import httpx
import pytest

from app.catalog import sales_erp, tagplus_oauth
from app.catalog.monthly_erp import BAHIA, MonthWindow
from app.catalog.stock_erp import ERPUnavailable, STORES
from app.config import Settings
from tests.test_replenishment import replenishment_app


STORE_ID = "e8f43d01-6fb0-4be0-837f-d25aa7ad94a2"


def test_cci_sales_reads_only_scoped_synced_items(replenishment_app, monkeypatch):
    client, _, _ = replenishment_app
    requested = []

    def source(request):
        requested.append(request)
        if request.url.path.endswith("/stores"):
            return httpx.Response(200, headers={"Content-Range": "0-0/1"}, json=[
                {"id": STORE_ID, "name": "Loja CCI", "provider": "cci"}
            ])
        assert request.url.path.endswith("/cci_sales_items")
        assert request.url.params["store_id"] == f"eq.{STORE_ID}"
        assert request.url.params["and"] == "(sold_at.gte.2026-02-01,sold_at.lt.2026-03-01)"
        assert request.url.params["limit"] == "25"
        assert request.url.params["offset"] == "25"
        assert all(field not in request.url.params["select"] for field in ("customer_name", "seller_name", "cost", "payment"))
        return httpx.Response(200, headers={"Content-Range": "25-25/26"}, json=[{
            "id": "item-1", "store_id": STORE_ID, "sale_number": "0005", "sold_at": "2026-02-15",
            "sold_time": "14:03:00", "product_external_id": "0001", "description": "Filtro",
            "unit": "UN", "quantity": "1.5", "line_total": "22.50", "returned_at": "2026-02-16",
            "synced_at": "2026-02-16T20:05:00Z", "customer_name": "Nunca expor",
        }])

    monkeypatch.setattr(sales_erp, "source_client", lambda _: httpx.Client(
        base_url="https://source.test/rest/v1/", transport=httpx.MockTransport(source),
    ))
    response = client.get("/api/compras/v1/vendas", params={"loja_id": "rr-motos", "mes": "2026-02", "pagina": 2})
    assert response.status_code == 200, response.text
    assert response.headers["Cache-Control"] == "private, no-store"
    data = response.json()
    assert data["erp"] == "cci" and data["pagina"] == 2 and not data["tem_proxima"]
    assert data["sincronizado_em"].startswith("2026-02-16T20:05")
    assert data["itens"] == [{
        "venda": "0005", "data": "2026-02-15T14:03:00-03:00", "codigo": "0001", "descricao": "Filtro",
        "unidade": "UN", "quantidade": 1.5, "valor": 22.5, "situacao": "Devolução registrada",
    }]
    assert len(requested) == 2
    assert client.get("/api/compras/v1/ciclos").json() == []


def test_tagplus_sales_reads_api_page_and_checks_confirmation_month(replenishment_app, monkeypatch):
    client, _, _ = replenishment_app
    credentials = []

    def auth(_settings, store, _now):
        credentials.append(store.alias)
        return "token-test"

    def source(request):
        assert request.url.path == "/vendas"
        assert request.headers["Authorization"] == "Bearer token-test"
        assert request.headers["X-Api-Version"] == "2.0"
        assert request.headers["X-Data-Filter"] == "data_confirmacao"
        assert request.url.params["since"] == "2026-01-31 00:00:00"
        assert request.url.params["until"] == "2026-03-02 23:59:59"
        assert request.url.params["page"] == "1"
        return httpx.Response(200, json=[
            {"numero": "0123", "data_confirmacao": "2026-03-01T01:00:00Z", "status": "Confirmada", "cliente": "Privado",
             "itens": [{"produto": {"codigo": "0007", "descricao": "Filtro"}, "unidade_saida": {"sigla": "UN"},
                        "qtd": 3, "valor_subtotal": "90.10", "custo": "32.00"}]},
            {"numero": "0124", "data_confirmacao": "2026-03-01T04:00:00Z", "itens": []},
            {"numero": "0125", "itens": []},
            {"numero": "0126", "data_confirmacao": "2026-02-28T10:00:00-03:00", "itens": []},
        ])

    monkeypatch.setattr(sales_erp, "sales_tagplus_token", auth)
    monkeypatch.setattr(sales_erp, "tagplus_client", lambda: httpx.Client(
        base_url="https://api.tagplus.com.br", transport=httpx.MockTransport(source),
    ))
    response = client.get("/api/compras/v1/vendas", params={"loja_id": "rr-autopecas", "mes": "2026-02"})
    assert response.status_code == 200, response.text
    data = response.json()
    assert credentials == ["rr-autopecas"]
    assert data["erp"] == "tagplus" and data["vendas_omitidas"] == 3
    assert data["itens"] == [{
        "venda": "0123", "data": "2026-02-28T22:00:00-03:00", "codigo": "0007", "descricao": "Filtro",
        "unidade": "UN", "quantidade": 3, "valor": 90.10, "situacao": "Confirmada",
    }]


def test_sales_returns_empty_and_source_error_without_creating_cycles(replenishment_app, monkeypatch):
    client, _, _ = replenishment_app
    monkeypatch.setattr(sales_erp, "sales_tagplus_token", lambda *_: "token-test")
    status = 200
    monkeypatch.setattr(sales_erp, "tagplus_client", lambda: httpx.Client(
        base_url="https://api.tagplus.com.br", transport=httpx.MockTransport(
            lambda request: httpx.Response(status, json=[])
        ),
    ))
    query = {"loja_id": "rr-autopecas", "mes": "2026-02"}
    empty = client.get("/api/compras/v1/vendas", params=query)
    assert empty.status_code == 200 and empty.json()["itens"] == []
    status = 403
    unauthorized = client.get("/api/compras/v1/vendas", params=query)
    assert unauthorized.status_code == 503 and "não autorizou" in unauthorized.json()["detail"]
    assert client.get("/api/compras/v1/vendas", params={**query, "loja_id": "outra"}).status_code == 422
    assert client.get("/api/compras/v1/vendas", params={**query, "pagina": 0}).status_code == 422
    assert client.get("/api/compras/v1/ciclos").json() == []


def test_cci_does_not_show_future_hours_and_preserves_same_day_without_time(monkeypatch):
    def source(request):
        if request.url.path.endswith("/stores"):
            return httpx.Response(200, headers={"Content-Range": "0-0/1"}, json=[
                {"id": STORE_ID, "name": "Loja CCI", "provider": "cci"}
            ])
        assert request.url.params["and"] == "(sold_at.gte.2026-02-01,sold_at.lt.2026-02-16)"
        return httpx.Response(200, headers={"Content-Range": "0-1/2"}, json=[
            {"store_id": STORE_ID, "sale_number": "future", "sold_at": "2026-02-15", "sold_time": "16:00:00"},
            {"store_id": STORE_ID, "sale_number": "no-time", "sold_at": "2026-02-15"},
        ])
    monkeypatch.setattr(sales_erp, "source_client", lambda _: httpx.Client(
        base_url="https://source.test/rest/v1/", transport=httpx.MockTransport(source),
    ))
    window = MonthWindow("2026-02", datetime(2026, 2, 1, tzinfo=BAHIA), datetime(2026, 2, 15, 15, tzinfo=BAHIA), True)
    items, _, _, omitted = sales_erp.cci_page(Settings(), STORES["rr-motos"], window, 1)
    assert omitted == 1
    assert [(item["venda"], item["data"]) for item in items] == [("no-time", "2026-02-15")]


def test_tagplus_sales_requires_store_linked_token(monkeypatch):
    store = STORES["rr-autopecas"]
    instant = datetime(2026, 2, 15, tzinfo=UTC)
    with pytest.raises(ERPUnavailable, match="vinculadas à loja"):
        sales_erp.sales_tagplus_token(Settings(tagplus_access_token="other-tenant"), store, instant)

    def source(request):
        if request.url.path.endswith("/stores"):
            return httpx.Response(200, headers={"Content-Range": "0-0/1"}, json=[
                {"id": STORE_ID, "name": store.name, "provider": "tagplus"}
            ])
        assert request.url.path.endswith("/tagplus_connections")
        assert request.url.params["store_id"] == f"eq.{STORE_ID}"
        return httpx.Response(200, headers={"Content-Range": "0-0/1"}, json=[
            {"store_id": STORE_ID, "access_token": "right-tenant", "expires_at": "2026-02-16T00:00:00Z"}
        ])
    monkeypatch.setattr(sales_erp, "source_client", lambda path: httpx.Client(
        base_url="https://source.test/rest/v1/", transport=httpx.MockTransport(source),
    ))
    settings = Settings(tagplus_access_token="other-tenant", tagplus_credential_source_env_file=Path("link.env"))
    assert sales_erp.sales_tagplus_token(settings, store, instant) == "right-tenant"


@pytest.mark.parametrize("case", ["expired", "rejected", "scope", "still-rejected", "concurrent"])
def test_tagplus_sales_renews_store_credentials_and_retries_once(monkeypatch, tmp_path, case):
    path = tmp_path / "operator.env"
    path.write_text("TAGPLUS_CLIENT_ID=test-client\nTAGPLUS_CLIENT_SECRET=test-secret\n", encoding="utf-8")
    store = STORES["rr-autopecas"]
    instant = datetime(2026, 2, 15, 15, tzinfo=UTC)
    window = MonthWindow("2026-02", datetime(2026, 2, 1, tzinfo=BAHIA), instant, True)
    connection_id = "4a3c1cc5-4ea2-42c0-b1bd-6494a96e3061"
    updated_at = "2026-02-14T10:00:00+00:00"
    fresh = {"access_token": "new-access", "refresh_token": "new-refresh", "token_type": "bearer",
             "expires_at": "2026-02-16T15:00:00+00:00"}
    credentials = {"id": connection_id, "store_id": STORE_ID, "access_token": "old-access",
                   "refresh_token": "old-refresh", "updated_at": updated_at,
                   "expires_at": "2026-02-14T12:00:00+00:00" if case in ("expired", "concurrent")
                   else "2026-02-15T20:00:00+00:00"}
    oauth_calls = []
    saves = []
    sales_calls = []

    def source(request):
        if request.url.path.endswith("/stores"):
            return httpx.Response(200, headers={"Content-Range": "0-0/1"}, json=[
                {"id": STORE_ID, "name": store.name, "provider": "tagplus"},
            ])
        assert request.url.path.endswith("/tagplus_connections")
        assert request.url.params["store_id"] == f"eq.{STORE_ID}"
        if request.method == "PATCH":
            assert request.url.params["id"] == f"eq.{connection_id}"
            assert request.url.params["updated_at"] == f"eq.{updated_at}"
            assert request.headers["Prefer"] == "return=representation"
            saved = json.loads(request.content)
            assert saved == fresh
            saves.append(saved)
            credentials.update(saved)
            return httpx.Response(200, json=[{"id": connection_id, "store_id": STORE_ID}])
        fields = request.url.params["select"].split(",")
        return httpx.Response(200, headers={"Content-Range": "0-0/1"}, json=[
            {field: credentials[field] for field in fields},
        ])

    def oauth(request):
        assert request.method == "POST" and request.url.path == "/oauth2/token"
        assert request.headers["Content-Type"] == "application/x-www-form-urlencoded"
        assert parse_qs(request.content.decode()) == {
            "grant_type": ["refresh_token"], "refresh_token": ["old-refresh"],
            "client_id": ["test-client"], "client_secret": ["test-secret"],
        }
        oauth_calls.append(request)
        if case == "concurrent":
            credentials.update(fresh)
            return httpx.Response(400, json={"error": "invalid_grant"})
        return httpx.Response(200, json={**fresh, "expires_in": 86400})

    def sales(request):
        assert request.url.path == "/vendas"
        auth = request.headers["Authorization"]
        sales_calls.append(auth)
        if case == "scope":
            return httpx.Response(401, json={"error_code": "escopo_nao_autorizado"})
        if auth == "Bearer old-access" or case == "still-rejected":
            return httpx.Response(401, json={})
        assert auth == "Bearer new-access"
        return httpx.Response(200, json=[])

    monkeypatch.setattr(sales_erp, "source_client", lambda _: httpx.Client(
        base_url="https://source.test/rest/v1/", transport=httpx.MockTransport(source),
    ))
    for module, handler in ((tagplus_oauth, oauth), (sales_erp, sales)):
        monkeypatch.setattr(module, "tagplus_client", lambda handler=handler: httpx.Client(
            base_url="https://api.tagplus.com.br", transport=httpx.MockTransport(handler),
        ))
    settings = Settings(erp_source_env_file=path)
    if case in ("scope", "still-rejected"):
        with pytest.raises(ERPUnavailable, match="não autorizou"):
            sales_erp.tagplus_page(settings, store, window, instant, 1)
    else:
        assert sales_erp.tagplus_page(settings, store, window, instant, 1)[0] == []
        assert sales_erp.sales_tagplus_token(settings, store, instant) == "new-access"
    assert len(oauth_calls) == (0 if case == "scope" else 1)
    assert len(saves) == (0 if case in ("scope", "concurrent") else 1)
    assert sales_calls == ({
        "expired": ["Bearer new-access"], "rejected": ["Bearer old-access", "Bearer new-access"],
        "scope": ["Bearer old-access"], "still-rejected": ["Bearer old-access", "Bearer new-access"],
        "concurrent": ["Bearer new-access"],
    }[case])


def test_tagplus_current_day_requires_confirmed_hour(monkeypatch):
    instant = datetime(2026, 2, 15, 15, tzinfo=BAHIA)
    window = MonthWindow("2026-02", datetime(2026, 2, 1, tzinfo=BAHIA), instant, True)
    monkeypatch.setattr(sales_erp, "sales_tagplus_token", lambda *_: "token-test")
    monkeypatch.setattr(sales_erp, "tagplus_client", lambda: httpx.Client(
        base_url="https://api.tagplus.com.br", transport=httpx.MockTransport(
            lambda request: httpx.Response(200, json=[
                {"numero": "03", "data_confirmacao": "2026-02-15", "itens": [{}]},
                {"numero": "04", "data_confirmacao": "2026-02-15T14:00:00", "itens": [{}]},
            ])
        ),
    ))
    items, _, _, omitted = sales_erp.tagplus_page(Settings(), STORES["rr-autopecas"], window, instant, 1)
    assert omitted == 1 and [item["venda"] for item in items] == ["04"]


def test_cci_pages_complete_sales_even_when_a_source_batch_splits_a_sale(replenishment_app, monkeypatch):
    client, _, _ = replenishment_app
    monkeypatch.setattr(sales_erp, "SALES_PAGE_SIZE", 2)
    monkeypatch.setattr(sales_erp, "CCI_SALE_BATCH_SIZE", 2)
    # A segunda venda ocupa vários lotes. A terceira reutiliza o número em outro horário.
    rows = [
        {"id": str(index), "store_id": STORE_ID, "sale_number": number, "sold_at": day,
         "sold_time": "14:00:00" if index < 5 else "13:00:00",
         "product_external_id": str(index), "quantity": 2, "unit_price": "6.00", "discount_amount": "1.00",
         "line_total": "11.00" if index < 5 else None}
        for index, (day, number) in enumerate([
            ("2026-02-16", "003"), ("2026-02-16", "002"), ("2026-02-16", "002"),
            ("2026-02-16", "002"), ("2026-02-16", "002"), ("2026-02-16", "002"),
        ])
    ]

    def source(request):
        if request.url.path.endswith("/stores"):
            return httpx.Response(200, headers={"Content-Range": "0-0/1"}, json=[
                {"id": STORE_ID, "name": "Loja CCI", "provider": "cci"}
            ])
        assert request.url.params["store_id"] == f"eq.{STORE_ID}"
        assert "sale_number.desc" in request.url.params["order"]
        offset = int(request.url.params["offset"])
        return httpx.Response(200, headers={"Content-Range": f"{offset}-{offset + 1}/{len(rows)}"},
                              json=rows[offset:offset + 2])

    monkeypatch.setattr(sales_erp, "source_client", lambda _: httpx.Client(
        base_url="https://source.test/rest/v1/", transport=httpx.MockTransport(source),
    ))
    query = {"loja_id": "rr-motos", "mes": "2026-02", "visao": "vendas"}
    first_response = client.get("/api/compras/v1/vendas", params=query)
    assert first_response.status_code == 200
    first = first_response.json()
    assert first["tem_proxima"]
    assert [sale["numero"] for sale in first["vendas"]] == ["003", "002"]
    sale = first["vendas"][1]
    assert [item["codigo"] for item in sale["itens"]] == ["1", "2", "3", "4"]
    assert sale["soma_itens"] == 44
    assert sale["valor_total"] is None
    assert [sale["itens"][0][field] for field in ("preco_unitario", "desconto", "valor")] == [6, 1, 11]
    second_response = client.get("/api/compras/v1/vendas", params={**query, "pagina": 2})
    assert second_response.status_code == 200
    second = second_response.json()
    assert not second["tem_proxima"]
    assert [(sale["numero"], sale["data"], sale["soma_itens"]) for sale in second["vendas"]] == [
        ("002", "2026-02-16T13:00:00-03:00", None)
    ]
    monkeypatch.setattr(sales_erp, "MAX_PAGE", 1)
    limited = client.get("/api/compras/v1/vendas", params=query).json()
    assert limited["limite_paginas"] and not limited["tem_proxima"]
    assert client.get("/api/compras/v1/vendas", params={**query, "visao": "outra"}).status_code == 422


def test_grouped_cci_rejects_changed_boundary_with_the_same_row_count(replenishment_app, monkeypatch):
    client, _, _ = replenishment_app
    monkeypatch.setattr(sales_erp, "CCI_SALE_BATCH_SIZE", 2)

    def source(request):
        if request.url.path.endswith("/stores"):
            return httpx.Response(200, headers={"Content-Range": "0-0/1"}, json=[
                {"id": STORE_ID, "name": "Loja CCI", "provider": "cci"}
            ])
        offset = int(request.url.params["offset"])
        indexes = [0, 1] if offset == 0 else [2, 3]
        return httpx.Response(200, headers={"Content-Range": f"{offset}-{offset + 1}/3"}, json=[
            {"id": str(index), "store_id": STORE_ID, "sale_number": "1", "sold_at": "2026-02-16"}
            for index in indexes
        ])

    monkeypatch.setattr(sales_erp, "source_client", lambda _: httpx.Client(
        base_url="https://source.test/rest/v1/", transport=httpx.MockTransport(source),
    ))
    response = client.get("/api/compras/v1/vendas", params={
        "loja_id": "rr-motos", "mes": "2026-02", "visao": "vendas",
    })
    assert response.status_code == 503 and "mudaram durante a consulta" in response.json()["detail"]


def test_grouped_cci_omits_boundary_row_once_and_separates_unnumbered_sales(replenishment_app, monkeypatch):
    client, _, _ = replenishment_app
    monkeypatch.setattr(sales_erp, "SALES_PAGE_SIZE", 2)
    rows = [
        {"id": str(index), "store_id": STORE_ID, "sale_number": number, "sold_at": "2026-02-16",
         "sold_time": time, "product_external_id": str(index)}
        for index, (number, time) in enumerate([
            ("2", "14:00:00"), ("1", "14:00:00"), ("1", "horário inválido"), ("", None), ("", None),
        ])
    ]

    def source(request):
        if request.url.path.endswith("/stores"):
            return httpx.Response(200, headers={"Content-Range": "0-0/1"}, json=[
                {"id": STORE_ID, "name": "Loja CCI", "provider": "cci"}
            ])
        return httpx.Response(200, headers={"Content-Range": "0-4/5"}, json=rows)

    monkeypatch.setattr(sales_erp, "source_client", lambda _: httpx.Client(
        base_url="https://source.test/rest/v1/", transport=httpx.MockTransport(source),
    ))
    query = {"loja_id": "rr-motos", "mes": "2026-02", "visao": "vendas"}
    first = client.get("/api/compras/v1/vendas", params=query).json()
    second = client.get("/api/compras/v1/vendas", params={**query, "pagina": 2}).json()
    assert first["vendas_omitidas"] == 1 and second["vendas_omitidas"] == 0
    assert [(sale["numero"], sale["itens"][0]["codigo"]) for sale in second["vendas"]] == [(None, "3"), (None, "4")]


def test_grouped_tagplus_preserves_sale_and_line_values_independently(replenishment_app, monkeypatch):
    client, _, _ = replenishment_app
    monkeypatch.setattr(sales_erp, "sales_tagplus_token", lambda *_: "token-test")
    monkeypatch.setattr(sales_erp, "tagplus_client", lambda: httpx.Client(
        base_url="https://api.tagplus.com.br", transport=httpx.MockTransport(
            lambda request: httpx.Response(200, json=[
                {"numero": "001", "data_confirmacao": "2026-02-15T13:00:00", "valor_total": "13.10",
                 "valor_fatura_bruto": "14.20",
                 "itens": [{"descricao": "Peça", "qtd": 2, "valor_unitario": "7.10", "valor_desconto": "1.00",
                            "valor_subtotal": "13.20"}]},
                {"numero": "002", "data_confirmacao": "2026-02-15T14:00:00",
                 "valor_fatura_bruto": "50",
                 "itens": [{"descricao": "Filtro"}, {"descricao": "Parafuso", "valor_subtotal": 0}]},
            ])
        ),
    ))
    response = client.get("/api/compras/v1/vendas", params={
        "loja_id": "rr-autopecas", "mes": "2026-02", "visao": "vendas",
    })
    assert response.status_code == 200
    first, second = response.json()["vendas"]
    assert (first["numero"], first["valor_total"], first["soma_itens"]) == ("001", 13.10, 13.20)
    assert (first["itens"][0]["preco_unitario"], first["itens"][0]["desconto"]) == (7.10, 1.00)
    assert second["valor_total"] is None and second["soma_itens"] is None
    assert [item["valor"] for item in second["itens"]] == [None, 0]
