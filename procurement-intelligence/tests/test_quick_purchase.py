"""Verificações ponta a ponta da compra rápida e dos bloqueios comerciais."""
from io import BytesIO
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient
from reportlab.pdfgen.canvas import Canvas

from app.config import Settings
from app.ingestion.pdf_extractor import Extracted
from app.main import create_app
from app.models.schemas import RawItem, Terms
from app.pricing.quick_purchase import Quote, load_demand, plan
from examples.seed import quotation_pdf


def upload(vendor: str, *rows: list[str]) -> tuple[str, tuple[str, bytes, str]]:
    return "cotacoes", (f"{vendor}.pdf", quotation_pdf(vendor, list(rows)), "application/pdf")


def test_quick_purchase_report_and_local_ai(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    def post(url: str, *, headers: dict, json: dict, timeout: int, trust_env: bool) -> httpx.Response:
        assert url == "http://127.0.0.1:11434/v1/chat/completions"
        assert not trust_env
        evidence = json["messages"][-1]["content"]
        assert "itens_no_rascunho" in evidence
        assert all(term not in evidence for term in ("Bosch", "Axios", "FX-20", "37.90", "cotacao-b"))
        return httpx.Response(200, request=httpx.Request("POST", url), json={
            "choices": [{"message": {"content": '{"explicacao":"Confirme a quantidade."}'}}],
        })

    monkeypatch.setattr(httpx, "post", post)
    settings = Settings(data_dir=tmp_path, llm_url="http://127.0.0.1:11434/v1", llm_model="local")
    with TestClient(create_app(settings)) as client:
        result = client.post(
            "/api/compra-rapida",
            data={"fornecedores": ["cotacao-a", "cotacao-b"],
                  "pedido": "2 Cabo de vela Uno Fire Bosch FX-20 ou outra marca\n3 Bucha da bandeja Uno Axios AX-10"},
            files=[
                upload("cotacao-a", ["A-111", "Cabo de vela Uno Fire", "UN", "4", "R$ 41,90", "Bosch", "FX-20"],
                       ["A-191", "Bucha da bandeja Uno", "UN", "1", "R$ 17,00", "Axios", "AX-10"]),
                upload("cotacao-b", ["B-800", "Cabo de vela Uno Fire", "UN", "4", "R$ 37,90", "Bosch", "FX-20"]),
            ],
        )
    assert result.status_code == 200, result.text
    report = result.json()
    order, = report["pedidos"]
    item, = order["itens"]
    pending, = report["pendencias"]
    assert (order["fornecedor"], order["arquivo_pdf"], order["moeda"], order["subtotal"]) == (
        "cotacao-b", "cotacao-b.pdf", "BRL", "75.80")
    assert (item["quantidade"], item["codigo_pedido"], item["pagina"]) == (2, "B-800", 1)
    assert any("FX-20" in reason for reason in item["justificativas"])
    assert pending["item"] == 2 and "quantidade cotada" in pending["motivo"]
    assert report["ia"] == {"status": "concluida", "analise": "Confirme a quantidade."}
    assert not (tmp_path / "procurement.db").exists()


def test_pdf_order_parsing(tmp_path: Path) -> None:
    buffer = BytesIO()
    pdf = Canvas(buffer)
    for index, desc in enumerate(("Cabo de vela Uno Fire Bosch FX-20", "Produto sem oferta"), 1):
        pdf.drawString(50, 790, "Pedido")
        pdf.drawString(50, 770, "Item Qtd. Descrição")
        pdf.drawString(50, 750, f"{index:02d} 02 {desc}")
        pdf.drawString(50, 50, f"{index} / 2")
        pdf.showPage()
    pdf.save()
    with TestClient(create_app(Settings(data_dir=tmp_path))) as client:
        response = client.post("/api/compra-rapida", data={"fornecedores": ["Varejo"]}, files=[
            ("pedido_pdf", ("pedido.pdf", buffer.getvalue(), "application/pdf")),
            upload("Varejo", ["A-111", "Cabo de vela Uno Fire", "UN", "4", "R$ 41,90", "Bosch", "FX-20"]),
        ])
        bad = client.post("/api/compra-rapida", data={"fornecedores": ["Varejo"], "pedido": "2,5 Cabo"},
                          files=[upload("Varejo", ["A-111", "Cabo de vela Uno Fire", "UN",
                                                  "4", "R$ 41,90", "Bosch", "FX-20"])])
    assert response.status_code == 200, response.text
    assert response.json()["pedidos"][0]["itens"][0]["quantidade"] == 2
    assert response.json()["pendencias"][0]["item"] == 2
    assert bad.status_code == 422


def quoted(description: str, **fields: str) -> Quote:
    raw = {"codigo": "V-1", "marca": "Bosch", "referencia": "FX-20", "unidade": "UN",
           "quantidade": "4", "preco_unitario": "18,10", **fields}
    return Quote("Loja", "loja.pdf", Extracted(
        termos=Terms(moeda="BRL"), itens=[RawItem(page=1, row=2, descricao=description, **raw)],
        paginas=[], avisos=[],
    ))


@pytest.mark.parametrize(("description", "offer", "reason"), [
    ("2 JG Juntas Uno Bosch FX-20", quoted("Juntas Uno"), "embalagem"),
    ("2 KIT Juntas Uno Bosch FX-20", quoted("Juntas Uno"), "embalagem"),
    ("2 Caixa Juntas Uno Bosch FX-20", quoted("Juntas Uno"), "embalagem"),
    ("2 Amortecedor diant Uno Bosch FX-20", quoted("Amortecedor tras Uno"), "posição"),
    ("2 Cabo Uno Bosch FX-20 ou somente nos modelos turbo", quoted("Cabo Uno"), "alternativa"),
    ("2 Cabo Uno Bosch FX-20", quoted("Cabo Uno", quantidade_disponivel="1"), "estoque"),
    ("2 Cabo Uno Bosch FX-20", quoted("Cabo Uno", referencia="FX-21"), "identidade"),
    ("2 Cabo Uno Bosch FX-20", quoted("Cabo Uno", preco_total="112,50"), "preço"),
])
def test_quick_purchase_holds_conflicts(description: str, offer: Quote, reason: str) -> None:
    result = plan(load_demand(description), [offer], Settings())
    assert not result["pedidos"]
    assert reason in result["pendencias"][0]["motivo"]


def test_shared_stock_is_not_allocated_twice() -> None:
    demands = load_demand("3 Cabo Uno Bosch FX-20\n3 Cabo Uno Bosch FX-20")
    quote = quoted("Cabo Uno")
    result = plan(demands, [quote, quote], Settings())
    assert not result["pedidos"]
    assert len(result["pendencias"]) == 2
    assert all("mesma oferta" in p["motivo"] for p in result["pendencias"])


def test_remote_model_is_disabled(monkeypatch: pytest.MonkeyPatch) -> None:
    def block(*args: object, **kwargs: object) -> None:
        pytest.fail("A compra rápida não deve consultar provedor de IA externo")

    monkeypatch.setattr(httpx, "post", block)
    settings = Settings(llm_url="https://exemplo.invalid/v1", llm_model="remoto")
    result = plan(load_demand("2 Cabo Uno Bosch FX-20"), [quoted("Cabo Uno")], settings)
    assert result["pedidos"]
    assert result["ia"] == {"status": "desativada", "analise": None}
