"""Integra o coordenador, ERP somente leitura e entrada de reposição."""
import csv
import io
from datetime import UTC, datetime

import httpx
import pytest
from fastapi.testclient import TestClient

from app.catalog import monthly_erp
from app.config import Settings
from app.main import create_app
from app.pricing import monthly_agent

MOTOS = "11111111-1111-4111-8111-111111111111"
AUTO = "22222222-2222-4222-8222-222222222222"
MONTH = "2024-02"
PATH = "/api/estoque/erp"
SYNCED = "2024-03-01T10:00:00+00:00"


@pytest.fixture
def client(tmp_path):
    app = create_app(Settings(data_dir=tmp_path))
    with TestClient(app, base_url="http://127.0.0.1:8000", client=("127.0.0.1", 49153)) as connection:
        yield connection


def transport(handler, host="https://source.example/rest/v1/"):
    return httpx.Client(base_url=host, transport=httpx.MockTransport(handler))


def counted(request, rows, total=None):
    assert request.method == "GET"
    assert request.headers["Prefer"] == "count=exact"
    count = len(rows) if total is None else total
    interval = f"0-{len(rows) - 1}" if rows else "*"
    return httpx.Response(200, json=rows, headers={"Content-Range": f"{interval}/{count}"})


def paginated(request, rows):
    params = request.url.params
    assert "offset" not in params
    if params["select"] == "id":
        return counted(request, [{"id": rows[-1]["id"]}] if rows else [], len(rows))
    cursor = params.get("id", "gt.").removeprefix("gt.")
    return httpx.Response(200, json=[row for row in rows if row["id"] > cursor][:1])


def product(row_id, external_id, store, provider, *, stock=1, unit="UN", cost="15.50"):
    return {
        "id": row_id, "external_id": external_id, "store_id": store, "provider": provider,
        "stock": stock, "description": "Cabo de vela Uno", "cost_price": cost, "synced_at": SYNCED,
        "cci_unit": unit if provider == "cci" else None, "tagplus_unit": unit if provider == "tagplus" else None,
        "tagplus_code": "COM-008" if provider == "tagplus" else None,
    }


def cci_row(row_id, movement, *, item="0044", qty=2, **details):
    return {
        "id": row_id, "store_id": MOTOS, "item_external_id": movement, "product_external_id": item,
        "sale_number": f"venda-{movement}",
        "sold_at": f"{MONTH}-29", "sold_time": "21:30:00", "unit": "UN", "quantity": qty,
        "returned_at": None, "synced_at": SYNCED, **details,
    }


def tagplus_row(receipt, items, **details):
    return {"id": receipt, "data_confirmacao": f"{MONTH}-28 12:55:00", "status": "CONFIRMADA", "itens": items, **details}


def tagplus_item(item, qty, **details):
    return {"id": item, "produto": {"id": 77, "unidade": {"sigla": "UND"}}, "qtd": qty, **details}


def test_month_boundaries_use_bahia_and_do_not_project_partial_month():
    now = datetime.fromisoformat("2024-03-01T01:30:00+00:00")
    open_month = monthly_erp.month_window(MONTH, now)
    assert open_month.start.isoformat() == "2024-02-01T00:00:00-03:00"
    assert open_month.partial and open_month.end.isoformat() == "2024-02-29T22:30:00-03:00"
    with pytest.raises(ValueError, match="ainda não começou"):
        monthly_erp.month_window("2024-03", now)
    closed_month = monthly_erp.month_window(MONTH, datetime.fromisoformat("2024-03-01T03:00:00+00:00"))
    assert not closed_month.partial and closed_month.end.isoformat() == "2024-03-01T00:00:00-03:00"


def test_cci_monthly_agent_reads_scoped_sales_deduplicates_and_emits_compatible_pr(client, monkeypatch):
    sales = [
        cci_row("1", "sale-a", qty=3),
        cci_row("2", "sale-a", qty=3),
        cci_row("3", "sale-b", qty=2),
        cci_row("4", "sale-return", qty=10, returned_at="2024-03-01", full_return=True),
        cci_row("5", "sale-cancel", qty=7, sale_status="CANCELADA"),
        cci_row("6", "sale-unknown-unit", item="0045"),
        cci_row("7", "sale-conflict-unit", item="0046"),
    ]
    products = [
        product("1", "0044", MOTOS, "cci", stock=2),
        product("2", "0045", MOTOS, "cci", unit=None),
        product("3", "0046", MOTOS, "cci", unit="CX"),
    ]

    def source(request):
        assert request.method == "GET"
        params = request.url.params
        if request.url.path.endswith("/stores"):
            assert params["provider"] == "eq.cci"
            return counted(request, [{"id": MOTOS, "name": "R&R MOTOS", "provider": "cci"}])
        assert params["store_id"] == f"eq.{MOTOS}"
        if request.url.path.endswith("/cci_sales_items"):
            assert params["and"] == "(sold_at.gte.2024-02-01,sold_at.lt.2024-03-01)"
            return paginated(request, sales)
        assert request.url.path.endswith("/erp_products")
        assert params["provider"] == "eq.cci" and "external_id" not in params
        return paginated(request, products)

    monkeypatch.setattr(monthly_agent, "source_client", lambda _: transport(source))
    response = client.get(f"{PATH}/rr-motos/mensal", params={"mes": MONTH})
    assert response.status_code == 200, response.text
    report = response.json()
    assert response.headers["Cache-Control"] == "no-store"
    assert report["status"] == "concluido" and report["origem"]["loja"] == "rr-motos"
    assert report["resumo"] == {
        "vendas_liquidas": 9, "skus_vendidos": 3, "skus_com_compra": 1, "unidades_a_comprar": 3, "pendencias": 2,
    }
    assert [entry["sku"] for entry in report["pendencias"]] == ["0045", "0046"]
    assert any("1 repetição" in event["mensagem"] and "2 linha(s)" in event["mensagem"] for event in report["eventos"])
    planned_item = report["itens"][0]
    assert (planned_item["sku"], planned_item["quantidade_liquida_vendida"], planned_item["estoque_alvo"]) == ("0044", 5, 5)
    assert any("5 UN líquidos em 2 linha(s)" in proof for proof in planned_item["evidencias"])
    assert any("venda-sale-a/sale-a" in proof for proof in planned_item["evidencias"])
    assert {row["item_id"] for row in planned_item["proveniencia"]} == {"sale-a", "sale-b", "sale-return", "sale-cancel"}
    assert any("depois do mês" in warning for warning in report["avisos"])
    assert "2024-03-01T00:00:00-03:00" in report["eventos"][0]["mensagem"]
    table = list(csv.DictReader(io.StringIO(report["csv"]), delimiter=";"))
    assert (table[0]["sku"], table[0]["estoque_atual"], table[0]["estoque_alvo"]) == ("0044", "2", "5")
    files = {"estoque": (report["origem"]["arquivo"], report["csv"].encode("utf-8"), "text/csv")}
    planned = client.post("/api/estoque/reposicao", files=files)
    assert planned.status_code == 200, planned.text
    assert [(item["sku"], item["quantidade"]) for item in planned.json()["pr"]["itens"]] == [("0044", 3)]


@pytest.mark.parametrize("duplicate_catalog_sku", [False, True])
def test_tagplus_monthly_agent_uses_existing_scoped_token_and_all_pages(client, monkeypatch, duplicate_catalog_sku):
    receipt = tagplus_row(40, [tagplus_item(1, 2)], data_confirmacao="2024-03-01T02:59:59Z")
    returned = tagplus_item(3, 12, devolvido_em="2024-03-02")
    partial = tagplus_row(41, [tagplus_item(2, 6, quantidade_devolvida=2, devolvido=True, unidade="UN"), returned])
    cancelled = tagplus_row(42, [tagplus_item(4, 10)], status="Cancelada")
    before = tagplus_row(43, [tagplus_item(5, 100)], data_confirmacao="2024-02-01T02:59:59Z")
    after = tagplus_row(44, [tagplus_item(6, 100)], data_confirmacao="2024-03-01T03:00:00Z")
    product_catalog = product("1", "77", AUTO, "tagplus", stock=2, unit="PC", cost=None)
    products = [product_catalog]
    if duplicate_catalog_sku:
        products.append(product("2", "88", AUTO, "tagplus", stock=3, unit="UN"))
    pages = []

    def source(request):
        params = request.url.params
        if request.url.path.endswith("/stores"):
            assert params["name"] == "ilike.R&R Autopeças" and params["provider"] == "eq.tagplus"
            return counted(request, [{"id": AUTO, "name": "R&R AUTOPEÇAS", "provider": "tagplus"}])
        assert params["store_id"] == f"eq.{AUTO}"
        if request.url.path.endswith("/tagplus_connections"):
            assert params["select"] == "store_id,access_token,expires_at"
            return counted(request, [{"store_id": AUTO, "access_token": "fixture-token", "expires_at": "2099-12-01T00:00:00Z"}])
        assert request.url.path.endswith("/erp_products")
        assert params["provider"] == "eq.tagplus" and "external_id" not in params
        return paginated(request, products)

    def tagplus(request):
        assert request.method == "GET" and request.url.path == "/vendas"
        assert request.headers["Authorization"] == "Bearer fixture-token"
        assert request.headers["X-Data-Filter"] == "data_confirmacao"
        params = request.url.params
        assert params["since"] == "2024-01-31 00:00:00" and params["until"] == "2024-03-02 23:59:59"
        pages.append(int(params["page"]))
        return httpx.Response(200, json={1: [receipt, before], 2: [receipt, partial, cancelled, after], 3: []}[pages[-1]])

    monkeypatch.setattr(monthly_agent, "source_client", lambda _: transport(source))
    monkeypatch.setattr(monthly_agent, "tagplus_client", lambda: transport(tagplus, "https://tagplus.example"))
    response = client.get(f"{PATH}/rr-autopecas/mensal", params={"mes": MONTH})
    assert response.status_code == 200, response.text
    payload = response.json()
    assert pages == [1, 2, 3, 1, 2, 3]
    assert "fixture-token" not in response.text
    if duplicate_catalog_sku:
        assert payload["itens"] == [] and payload["csv"] == ""
        assert payload["pendencias"][0]["motivo"] == "SKU e unidade correspondem a mais de um produto no catálogo da loja."
        return
    [row] = payload["itens"]
    assert (row["sku"], row["unidade"], row["quantidade_liquida_vendida"], row["quantidade_a_comprar"]) == ("COM-008", "UN", 6, 4)
    assert row["custo_referencia"] is None
    assert payload["pendencias"] == []
    assert {entry["venda_id"] for entry in row["proveniencia"]} == {"40", "41", "42"}
    assert any("páginas apresentadas" in warning for warning in payload["avisos"])


@pytest.mark.parametrize("case", ["expirado", "401"])
def test_tagplus_failure_preserves_agent_events_and_never_refreshes(client, monkeypatch, case):
    def source(request):
        if request.url.path.endswith("/stores"):
            return counted(request, [{"id": AUTO, "name": "R&R Autopeças", "provider": "tagplus"}])
        assert request.url.path.endswith("/tagplus_connections")
        expiry = "2020-01-01T00:00:00Z" if case == "expirado" else "2099-01-01T00:00:00Z"
        return counted(request, [{"store_id": AUTO, "access_token": "fixture-token", "expires_at": expiry}])

    calls = []

    def tagplus(request):
        calls.append(request.method)
        assert request.method == "GET" and request.url.path == "/vendas"
        return httpx.Response(401, json={"error": "fixture-token"})

    monkeypatch.setattr(monthly_agent, "source_client", lambda _: transport(source))
    monkeypatch.setattr(monthly_agent, "tagplus_client", lambda: transport(tagplus, "https://tagplus.example"))
    response = client.get(f"{PATH}/rr-autopecas/mensal", params={"mes": MONTH})
    assert response.status_code == 503
    payload = response.json()
    assert payload["status"] == "falhou" and payload["csv"] == "" and payload["itens"] == []
    assert [event["etapa"] for event in payload["eventos"] if event["status"] == "falhou"] == ["vendas", "conclusao"]
    assert "fixture-token" not in response.text
    assert calls == ([] if case == "expirado" else ["GET"])


def test_cci_partial_month_excludes_rows_after_cutoff_and_preserves_unverified_time():
    now = datetime.fromisoformat("2024-02-29T12:30:00-03:00")
    window = monthly_erp.month_window(MONTH, now)
    rows = [
        cci_row("1", "before", sold_time="12:29:59"),
        cci_row("2", "after", sold_time="12:30:00"),
        cci_row("3", "unknown", item="0045", sold_time=None),
    ]
    with transport(lambda request: paginated(request, rows)) as source:
        movements = list(monthly_erp.cci_sales(source, MOTOS, window))
    run = monthly_agent.MonthlyRun(monthly_agent.ERPStore("rr-motos", "R&R Motos", "cci"), window)
    sales, blocked, _, _ = monthly_agent.aggregate_sales(run, movements)
    assert sales["0044"][0] == {"UN": 2}
    assert blocked == {"0045"} and run.pending[0]["sku"] == "0045"


def test_error_entries_require_valid_month_and_local_host(client):
    for month in ("2024-2", "2024-13", "2099-02"):
        assert client.get(f"{PATH}/rr-motos/mensal", params={"mes": month}).status_code == 422
    assert client.get(f"{PATH}/other/mensal", params={"mes": MONTH}).status_code == 404
    assert client.get(f"{PATH}/rr-motos/mensal", params={"mes": MONTH}, headers={"Host": "external.example"}).status_code == 403


def test_cci_return_without_quantity_blocks_other_sales_of_same_sku():
    now = datetime.fromisoformat("2024-03-01T12:30:00-03:00")
    window = monthly_erp.month_window(MONTH, now)
    rows = [cci_row("1", "normal"), cci_row("2", "returned-unclear", returned_at="2024-03-01")]
    with transport(lambda request: paginated(request, rows)) as source:
        movements = list(monthly_erp.cci_sales(source, MOTOS, window))
    run = monthly_agent.MonthlyRun(monthly_agent.ERPStore("rr-motos", "R&R Motos", "cci"), window)
    sales, blocked, _, _ = monthly_agent.aggregate_sales(run, movements)
    assert blocked == {"0044"}
    assert monthly_agent.make_plan(run, sales, blocked, {"0044": product("1", "0044", MOTOS, "cci")}, now) == []
    assert "quantidade devolvida comprovada" in run.pending[0]["motivo"]
    assert {row["item_id"] for row in run.pending[0]["proveniencia"]} == {"normal", "returned-unclear"}


@pytest.mark.parametrize("details", [{"quantidade": 3}, {"unidade": "CX"}, {"qtd_devolvida": 1, "quantidade_devolvida": 2}])
def test_tagplus_conflicting_sale_fields_are_not_an_automatic_purchase(details):
    now = datetime.fromisoformat("2024-03-01T12:30:00-03:00")
    window = monthly_erp.month_window(MONTH, now)
    sale = tagplus_row(40, [tagplus_item(1, 2, **details)])
    run = monthly_agent.MonthlyRun(monthly_agent.ERPStore("rr-autopecas", "R&R Autopeças", "tagplus"), window)
    sales, blocked, _, _ = monthly_agent.aggregate_sales(run, monthly_erp.tagplus_movements(sale, "40", window))
    assert sales == {} and blocked == {"77"}
    assert "divergentes" in run.pending[0]["motivo"]
    assert run.pending[0]["proveniencia"][0]["venda_id"] == "40"


@pytest.mark.parametrize(("case", "message"), [("repeat", "repetiu uma página"), ("update", "mudaram durante a leitura")])
def test_tagplus_repeated_pages_and_changed_complete_read_fail_closed(case, message):
    window = monthly_erp.month_window(MONTH, datetime(2024, 3, 2, tzinfo=UTC))
    reads = 0

    def tagplus(request):
        nonlocal reads
        page = request.url.params["page"]
        if page == "1":
            reads += 1
        records = [tagplus_row(40, [tagplus_item(1, reads)])] if page == "1" or case == "repeat" else []
        return httpx.Response(200, json=records)

    with transport(tagplus, "https://tagplus.example") as connection, pytest.raises(monthly_erp.ERPUnavailable, match=message):
        monthly_erp.tagplus_sales(connection, "fixture-token", window)


def test_scoped_catalog_rejects_content_change_with_same_ids_and_count():
    seen = 0

    def source(request):
        nonlocal seen
        if request.url.params["select"] != "id":
            seen += 1
        row = product("1", "0044", MOTOS, "cci", stock=1 if seen == 1 else True)
        return paginated(request, [row])

    store = monthly_agent.ERPStore("rr-motos", "R&R Motos", "cci")
    with transport(source) as connection, pytest.raises(monthly_erp.ERPUnavailable, match="mudou durante a paginação"):
        monthly_erp.current_catalog(connection, store, MOTOS)
