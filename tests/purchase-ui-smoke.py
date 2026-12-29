"""Após npm run build, execute com .venv/Scripts/python.exe. Exige Chrome e Playwright."""
import os
import subprocess
import tempfile
import time
from contextlib import contextmanager, suppress
from pathlib import Path
from io import BytesIO
from urllib.request import urlopen
from uuid import uuid4

from playwright.sync_api import expect, sync_playwright
from openpyxl import load_workbook

ROOT = Path(__file__).resolve().parents[1]
API = ROOT / "procurement-intelligence"
HOST = "http://127.0.0.1:3181"
TOKEN = uuid4().hex
SERVER = """
import uvicorn, os
from datetime import UTC, datetime, timedelta
from app.api import purchase_cycle_routes
from app.application import demand
from app.catalog.monthly_erp import SaleMovement
from app.main import app
from app.models.entities import Base
Base.metadata.create_all(app.state.database.engine)

def synthetic_erp(settings, store, window, now):
    movements = [SaleMovement('venda-teste', '0001', window.start + timedelta(days=1), 'UN', 30, False, 0)]
    if (window.end - window.start).days == 60:
        movements.append(SaleMovement('venda-sem-produto', None, window.start + timedelta(days=1), 'UN', 1, False))
    return {
        '0001': {'external_id': '0001', 'description': 'Cabo de vela Uno Fire', 'cci_unit': 'UN',
                 'stock': 2, 'synced_at': now.isoformat(), 'brand': 'Bosch', 'reference': 'FX-20'},
        '0002': {'external_id': '0002', 'description': 'Filtro sem movimento', 'cci_unit': 'UN',
                 'stock': 5, 'synced_at': now.isoformat()},
    }, movements

demand.read_direct = synthetic_erp

def synthetic_sales(settings, store, month, page, *, grouped=False):
    description = 'Cabo de vela Uno Fire' if store.alias == 'rr-motos' else 'Filtro de teste TagPlus'
    result = {'loja_id': store.alias, 'mes': month, 'pagina': page, 'tem_proxima': False}
    line = {'codigo': '0001', 'descricao': description, 'quantidade': 3, 'unidade': 'UN',
            'preco_unitario': 10, 'desconto': 2, 'valor': 28}
    if grouped:
        result['vendas'] = [
            {'numero': '0001', 'data': month + '-01', 'valor_total': 29, 'soma_itens': 28, 'itens': [line]},
            {'numero': '0002', 'data': month + '-02', 'valor_total': None, 'soma_itens': None,
             'itens': [{'descricao': 'Outro produto da loja', 'quantidade': 1}]},
        ]
    else:
        result['itens'] = [line]
    return result

def synthetic_stock(settings, store, page):
    description = 'Cabo de vela Uno Fire' if store.alias == 'rr-motos' else 'Filtro de teste TagPlus'
    return {'loja_id': store.alias, 'pagina': page, 'tem_proxima': False,
            'itens': [{'codigo': '0001', 'descricao': description, 'quantidade': 2, 'unidade': 'UN',
                       'sincronizado_em': datetime.now(UTC).isoformat()}]}

purchase_cycle_routes.list_sales = synthetic_sales
purchase_cycle_routes.list_stock = synthetic_stock

@app.get('/test-only')
def marker():
    return os.environ['TEST_MARKER']

server = uvicorn.Server(uvicorn.Config(app,host='127.0.0.1',port=8000,access_log=False))

@app.post('/test-only/{token}')
def shutdown(token: str):
    if token == os.environ['TEST_MARKER']:
        server.should_exit = True

server.run()
"""


@contextmanager
def server(args, folder, url, env, expected):
    process = subprocess.Popen(args, cwd=folder, env=env)
    try:
        for _ in range(120):
            if process.poll() is not None:
                raise RuntimeError("Não foi possível iniciar o servidor descartável")
            try:
                with urlopen(url, timeout=3) as response:
                    if expected in response.read():
                        break
                    raise RuntimeError("Porta ocupada por outro serviço")
            except OSError:
                time.sleep(0.5)
        else:
            raise TimeoutError(url)
        yield
    finally:
        if folder == API and process.poll() is None:
            with suppress(OSError, subprocess.TimeoutExpired):
                with urlopen(url + "/" + TOKEN, data=b"", timeout=3):
                    pass
                process.wait(timeout=10)
        if process.poll() is None:
            process.terminate()
            process.wait(timeout=15)


def check(page):
    page.set_default_timeout(20000)
    page.set_default_navigation_timeout(60000)
    browser_errors=[]
    api_errors=[]
    def page_error(error):
        browser_errors.append(str(error))
        print("Browser error:", error)
    page.on("pageerror", page_error)
    def response(result):
        if "/api/" in result.url:
            print("HTTP", result.status, result.url)
            if result.status>=400:
                api_errors.append((result.status,result.url))
    page.on("response",response)
    page.goto(HOST + "/compras",wait_until="domcontentloaded")
    page.get_by_role("heading", name="Análise de demanda", exact=True).wait_for(timeout=90000)
    evidence = os.environ.get("VERTICE_SMOKE_EVIDENCE")
    folder = Path(evidence) if evidence else None
    if folder:
        folder.mkdir(parents=True, exist_ok=True)
    page.set_viewport_size({"width": 1440, "height": 950})
    assert [button.inner_text() for button in page.locator(".mvp-nav button").all()] == [
        "Análise de demanda", "Comparar preços",
    ]
    page.get_by_role("region", name="Tabela de estoque").get_by_text("Cabo de vela Uno Fire").wait_for()
    page.get_by_role("button", name="Comparar preços", exact=True).click()
    assert not page.get_by_label("Seu nome (opcional)", exact=True).count()
    assert not page.get_by_role("button", name="Analisar estoque e vendas").count()
    header = "sku;descricao;unidade;quantidade;preco_unitario;marca;referencia;moeda\n"
    page.get_by_label("Arquivos de cotação", exact=True).set_input_files([
        {"name": filename, "mimeType": "text/csv", "buffer": (header + f"{code};Cabo de vela Uno;UN;4;{price};Bosch;FX-20;BRL\n").encode()}
        for filename, code, price in [("direto-a.csv", "A-200", 12), ("direto-b.csv", "B-400", 9)]
    ])
    page.get_by_label("Fornecedor de direto-a.csv").fill("Fornecedor Direto A")
    page.get_by_label("Fornecedor de direto-b.csv").fill("Fornecedor Direto B")
    with page.expect_response(lambda result: result.url.endswith("/cotacoes/comparar")) as direct:
        page.get_by_role("button", name="Comparar cotações", exact=True).click()
    assert direct.value.ok, direct.value.text()
    page.get_by_role("heading", name="O que comprar de cada fornecedor", exact=True).wait_for()
    page.get_by_role("region", name="Sugestões para Fornecedor Direto B").get_by_text("B-400", exact=True).wait_for()
    if folder:
        page.screenshot(path=folder / "comparacao-direta.png", full_page=True)
    page.get_by_role("button", name="Análise de demanda", exact=True).click()
    author = page.get_by_label("Seu nome (opcional)", exact=True)
    assert author.input_value() == ""
    stock = page.get_by_role("region", name="Tabela de estoque")
    sales = page.get_by_role("region", name="Itens da venda")
    stock.get_by_text("Cabo de vela Uno Fire").wait_for()
    assert not sales.is_visible()
    page.get_by_role("tab", name="Vendas", exact=True).click()
    sales.get_by_text("Cabo de vela Uno Fire").wait_for()
    sales.get_by_text("29,00", exact=False).wait_for()
    sales.get_by_text("10,00", exact=False).wait_for()
    page.get_by_role("button", name="Venda 0002", exact=False).click()
    sales.get_by_text("Outro produto da loja").wait_for()
    assert not sales.get_by_text("Cabo de vela Uno Fire").is_visible()
    viewport = page.viewport_size
    page.set_viewport_size({"width": 360, "height": 760})
    assert page.evaluate("document.body.scrollWidth <= window.innerWidth")
    page.set_viewport_size(viewport)
    assert not stock.is_visible()
    page.get_by_role("tab", name="R&R Autopeças").click()
    page.get_by_role("tab", name="Estoque", exact=True).click()
    stock.get_by_text("Filtro de teste TagPlus").wait_for()
    page.get_by_role("tab", name="Vendas", exact=True).click()
    sales.get_by_text("Filtro de teste TagPlus").wait_for()
    page.get_by_role("tab", name="R&R Motos").click()
    assert page.get_by_role("tab", name="Vendas", exact=True).get_attribute("aria-selected") == "true"
    sales.get_by_text("Cabo de vela Uno Fire").wait_for()
    page.get_by_role("tab", name="Estoque", exact=True).click()
    stock.get_by_text("Cabo de vela Uno Fire").wait_for()
    if folder:
        page.screenshot(path=folder / "estoque-e-vendas.png", full_page=True)
    page.locator('select[name="janela_dias"]:enabled option[value="90"]:checked').wait_for(state="attached")
    assert page.get_by_label("Dias de cobertura", exact=True).input_value() == "30"
    with page.expect_response(lambda result: result.url.endswith("/ciclos/analisar")) as analysis:
        page.get_by_role("button", name="Analisar demanda", exact=True).click()
    assert analysis.value.ok
    assert analysis.value.request.post_data_json["autor"] == "Operador não identificado"
    cycle = analysis.value.json()
    assert cycle["proveniencia"]["origem"] == "erp-direto:cci"
    page.get_by_role("heading", name="Lista de pedidos", exact=True).wait_for()
    quantity = page.get_by_label("Quantidade a comprar de 0001", exact=True)
    assert page.get_by_text("Filtro sem movimento", exact=True).count() == 0
    order = page.get_by_role("button", name="Gerar pedido (PDF)", exact=True)
    author.fill("   ")
    original_quantity = quantity.input_value()
    quantity.fill("7")
    assert order.is_disabled()
    prompts = []

    def stay(dialog):
        prompts.append(dialog.message)
        dialog.dismiss()

    page.on("dialog", stay)
    for label in ("Comparar preços", "Análise de demanda", "Atualizar compra"):
        page.get_by_role("button", name=label, exact=True).click()
        assert quantity.input_value() == "7"
    store = page.get_by_role("combobox", name="Loja", exact=True)
    store.select_option("rr-autopecas")
    assert store.input_value() == "rr-motos"
    assert quantity.input_value() == "7"
    assert len(prompts) == 4 and all("descartar os ajustes" in prompt for prompt in prompts)
    page.remove_listener("dialog", stay)
    page.once("dialog", lambda dialog: dialog.accept())
    with page.expect_response(lambda result: "/ciclos/lista-ativa?" in result.url) as reloaded:
        page.get_by_role("button", name="Atualizar compra", exact=True).click()
    same_list = reloaded.value.json()
    assert (same_list["id"], same_list["versao"]) == (cycle["id"], cycle["versao"])
    expect(quantity).to_have_value(original_quantity)
    expect(page.get_by_role("button", name="Salvar quantidades", exact=True)).to_have_count(0)
    quantity.fill("7")
    with page.expect_response(lambda result: result.url.endswith("/linhas/ajustar")) as saved:
        page.get_by_role("button", name="Salvar quantidades", exact=True).click()
    assert saved.value.ok, saved.value.status
    assert saved.value.request.post_data_json["autor"] == "Operador não identificado"
    page.get_by_role("link", name="Exportar lista", exact=True).wait_for()
    explanation_calls = []

    def explain(route):
        explanation_calls.append(route.request.post_data_json)
        route.fulfill(json={"explicacoes": ["Comprar 7 unidades pela necessidade registrada."]})

    page.route("**/api/compras/explicacoes", explain)
    page.get_by_role("button", name="Gerar explicações com Gemini (1 item)", exact=True).click()
    page.get_by_text("Comprar 7 unidades pela necessidade registrada.", exact=False).wait_for()
    page.reload()
    assert quantity.input_value() == "7"
    page.get_by_text("Comprar 7 unidades pela necessidade registrada.", exact=False).wait_for()
    assert page.get_by_role("button", name="Explicações do Gemini salvas", exact=True).is_disabled()
    with page.expect_download() as order_download:
        order.click()
    assert order_download.value.suggested_filename.endswith(".pdf")
    assert order_download.value.path().read_bytes().startswith(b"%PDF-")
    assert len(explanation_calls) == 1
    page.unroute("**/api/compras/explicacoes", explain)
    with page.expect_download() as demand_export:
        page.get_by_role("link", name="Exportar lista", exact=True).click()
    workbook = load_workbook(BytesIO(demand_export.value.path().read_bytes()), read_only=True)
    contents = list(workbook.active.values)
    assert [(row[0], row[5]) for row in contents[1:]] == [("0001", 7)], contents
    assert not any("custo" in str(value).lower() for value in contents[0]), contents[0]
    workbook.close()
    if folder:
        page.screenshot(path=folder / "lista-de-pedidos.png", full_page=True)
    page.get_by_role("button", name="Ir para comparação", exact=True).click()
    page.get_by_role("heading", name="Comparar preços", exact=True).wait_for()
    page.get_by_label("Arquivos de cotação", exact=True).wait_for()
    assert page.get_by_text("Cadastrar fornecedor").count() == 0
    result_url = HOST + "/compras?ciclo=" + cycle["id"] + "&aba=resultado"
    page.goto(result_url, wait_until="domcontentloaded")
    page.get_by_role("heading", name="Análise de demanda", exact=True).wait_for()
    assert page.get_by_role("button", name="Aprovar e exportar").count() == 0
    author.fill("  Comprador de teste  ")
    page.locator('select[name="janela_dias"]').select_option("60")
    with page.expect_response(lambda result: result.url.endswith("/ciclos/analisar")) as named_analysis:
        page.get_by_role("button", name="Analisar demanda", exact=True).click()
    assert named_analysis.value.ok
    assert named_analysis.value.request.post_data_json["autor"] == "Comprador de teste"
    page.get_by_text("Lista preliminar", exact=True).wait_for()
    page.get_by_role("region", name="Produtos da demanda").get_by_text("Cabo de vela Uno Fire").wait_for()
    assert page.get_by_role("link", name="Exportar lista", exact=True).count() == 0
    assert page.get_by_role("button", name="Ir para comparação", exact=True).count() == 0
    for path in ("/", "/painel", "/agente", "/compras?agentes=1", "/compras?legado=1",
                 "/compras?aba=cotacao-lista&ciclo=" + cycle["id"], "/compras?aba=importar", "/compras?aba=configuracoes", "/compras?aba=historico"):
        page.goto(HOST + path, wait_until="domcontentloaded")
        page.get_by_role("region", name="Tabela de estoque").get_by_text("Cabo de vela Uno Fire").wait_for()
        assert [item.inner_text() for item in page.locator(".mvp-nav button").all()] == [
            "Análise de demanda", "Comparar preços",
        ]
    assert not browser_errors, browser_errors
    assert not api_errors, api_errors
    print("OK: dois agentes, dois ERPs de teste, edição persistida, XLSX e comparação de dois fornecedores")


def main():
    env = {key: value for key, value in os.environ.items()
           if not key.startswith("PROCUREMENT_") and key != "OPENAI_API_KEY"}
    with tempfile.TemporaryDirectory() as folder:
        cci_settings = Path(folder) / "cci-teste.env"
        cci_settings.touch()
        env.update(PROCUREMENT_DATA_DIR=folder, TEST_MARKER=TOKEN, NEXT_TELEMETRY_DISABLED="1",
                   PROCUREMENT_LLM_PROVIDER="deterministico", PROCUREMENT_CCI_CONNECTOR_DIR=folder,
                   PROCUREMENT_CCI_ENV_FILE=str(cci_settings),
                   PROCUREMENT_ERP_SOURCE_ENV_FILE=str(Path(folder) / "erp-teste.env"))
        python = API / ".venv/Scripts/python.exe"
        with server([python, "-c", SERVER], API, "http://127.0.0.1:8000/test-only", env, TOKEN.encode()), \
             server(["node", "node_modules/next/dist/bin/next", "start", "-H", "127.0.0.1", "-p", "3181"],
                    ROOT, HOST+"/compras", env, b"V\xc3\xa9rtice"), sync_playwright() as play:
            browser = play.chromium.launch(channel="chrome", headless=True)
            page = browser.new_page()
            try:
                check(page)
            except Exception:
                with suppress(Exception):
                    print(page.locator("body").inner_text(timeout=1000)[:1800])
                raise
            finally:
                browser.close()


if __name__ == "__main__":
    main()
