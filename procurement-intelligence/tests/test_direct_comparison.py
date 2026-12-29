"""O upload direto funciona sem lista, ERP ou estado de compra."""
from io import BytesIO

import pytest
from fastapi.testclient import TestClient
from openpyxl import Workbook

from app.config import Settings
from app.main import create_app
from examples.seed import quotation_pdf


@pytest.fixture
def client(tmp_path):
    with TestClient(create_app(Settings(data_dir=tmp_path)), base_url="http://localhost",
                    client=("127.0.0.1", 50000)) as test_client:
        yield test_client
    assert not (tmp_path / "procurement.db").exists()


def csv(rows, name="cotacao.csv", extra_columns=""):
    columns = "sku;descricao;unidade;quantidade;preco_unitario;marca;referencia;moeda;embalagem;quantidade_por_embalagem;validade"
    content = "\n".join([columns + extra_columns, *rows]).encode()
    return "cotacoes", (name, content, "text/csv")


def compare(client, *files, suppliers=("Fornecedor A", "Fornecedor B")):
    return client.post("/api/compras/v1/cotacoes/comparar", files=files,
                       data={"fornecedores": list(suppliers)})


def test_selects_the_best_source_for_each_part_from_pdf_and_sheet(client):
    rows = [
        ["A-111", "Cabo de vela Uno Fire", "UN", "4", "R$ 41,90", "Bosch", "FX-20"],
        ["A-191", "Bucha da bandeja Uno", "UN", "4", "R$ 17,00", "Axios", "AX-10"],
        ["A-309", "Filtro de óleo", "UN", "4", "R$ 20,00", "Marca F", "FI-01"],
    ]
    workbook = Workbook()
    sheet = workbook.active
    sheet.title = "Proposta"
    sheet.append(["sku", "descricao", "unidade", "quantidade", "preco_unitario", "marca", "referencia", "moeda"])
    sheet.append(["B-800", "Cabo de vela Uno Fire", "UN", 4, 37.9, "Bosch", "FX-20", "BRL"])
    sheet.append(["B-811", "Bucha da bandeja Uno", "UN", 4, 21, "Axios", "AX-10", "BRL"])
    data = BytesIO()
    workbook.save(data)
    result = compare(client, ("cotacoes", ("a.pdf", quotation_pdf("Fornecedor A", rows), "application/pdf")),
                     ("cotacoes", ("b.xlsx", data.getvalue(), "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")))
    assert result.status_code == 200, result.text
    output = result.json()
    winners = {supplier["fornecedor"]: supplier["itens"][0] for supplier in output["fornecedores"]}
    assert winners["Fornecedor A"]["oferta"]["codigo"] == "A-191"
    assert winners["Fornecedor A"]["oferta"]["pagina"] == 1
    assert winners["Fornecedor B"]["oferta"]["codigo"] == "B-800"
    assert winners["Fornecedor B"]["oferta"]["preco_por_unidade_venda"] == 37.9
    assert winners["Fornecedor B"]["oferta"]["aba"] == "Proposta"
    assert winners["Fornecedor B"]["oferta"]["linha"] == 2
    assert output["pendencias"][0]["produto"] == "Filtro de óleo"


BASE = "A;Cabo de embreagem Honda CG;UN;4;25;Bosch;FX-20;BRL;;;"


@pytest.mark.parametrize(("other", "reason"), [
    ("B;Cabo de embreagem Honda CG;CX;4;2;Bosch;FX-20;BRL;caixa;10;", "embalagem"),
    ("B;Cabo de embreagem Honda CG;UN;5;2;Bosch;FX-20;BRL;;;", "quantidade"),
    ("B;Cabo de embreagem Honda CG;UN;4;2;Bosch;FX-20;USD;;;", "moedas"),
    ("B;Cabo de embreagem Honda CG;UN;4;2;Bosch;FX-20;BRL;;;2001-12-05", "vencida"),
    ("B;Cabo de acelerador Honda CG;UN;4;2;Bosch;FX-20;BRL;;;", "família"),
    ("B;Cabo de embreagem Honda CG;UN;4;2;Bosch;FX-21;BRL;;;", "identidade"),
])
def test_keeps_doubtful_offers_out_of_recommendations(client, other, reason):
    response = compare(client, csv([BASE]), csv([other]))
    assert response.status_code == 200, response.text
    result = response.json()
    assert result["fornecedores"] == []
    assert reason in result["pendencias"][0]["motivo"]
    assert result["pendencias"][0]["ofertas"][0]["linha"] == 2


def test_rejects_duplicate_supplier_and_keeps_unreadable_pdf_as_pending(client):
    same = compare(client, csv([BASE]), csv([BASE]), suppliers=("Auto Peças", "auto pecas"))
    assert same.status_code == 422
    unreadable = compare(client, csv([BASE]), ("cotacoes", ("invalido.pdf", b"sem PDF", "application/pdf")))
    assert unreadable.status_code == 200, unreadable.text
    result = unreadable.json()
    assert not result["fornecedores"]
    assert any("invalido.pdf" in alert for alert in result["avisos"])


def test_defers_if_freight_could_reverse_lowest_advertised_price(client):
    cheap = BASE.replace(";25;", ";10;") + ";30"
    higher = BASE.replace(";25;", ";12;") + ";0"
    response = compare(client, csv([cheap], extra_columns=";frete"), csv([higher], extra_columns=";frete"))
    assert response.status_code == 200, response.text
    result = response.json()
    assert not result["fornecedores"]
    pending, = result["pendencias"]
    assert "frete" in pending["motivo"]
    assert [offer["frete"] for offer in pending["ofertas"]] == ["30", "0"]


def test_rejects_same_cnpj_in_csv_and_xlsx_even_with_different_names(client):
    workbook = Workbook()
    workbook.active.append(["sku", "descricao", "unidade", "quantidade", "preco_unitario", "marca", "referencia", "moeda", "cnpj"])
    workbook.active.append(["B", "Cabo de embreagem Honda CG", "UN", 4, 12, "Bosch", "FX-20", "BRL", 4252011000110])
    data = BytesIO()
    workbook.save(data)
    response = compare(client, csv([BASE + ";04.252.011/0001-10"], extra_columns=";cnpj_fornecedor"),
                       ("cotacoes", ("b.xlsx", data.getvalue(), "application/octet-stream")))
    assert response.status_code == 422, response.text
    assert "mesmo CNPJ" in response.json()["detail"]


@pytest.mark.parametrize(("column", "label"), [("frete", "Frete"), ("desconto", "Desconto")])
def test_keeps_terms_entered_on_other_lines_of_the_same_spreadsheet(client, column, label):
    other_part = "AX;Filtro de óleo;UN;1;10;Mann;F-55;BRL;;;;30"
    first = csv([BASE + ";", other_part], extra_columns=f";{column}")
    second = csv([BASE.replace(";25;", ";15;")])
    response = compare(client, first, second)
    assert response.status_code == 200, response.text
    result = response.json()
    assert not result["fornecedores"]
    first_item = next(item for item in result["pendencias"] if item["produto"].startswith("Cabo"))
    assert "condições comerciais" in first_item["motivo"]
    evidence, = result["documentos_com_condicoes"]
    assert evidence["fornecedor"] == "Fornecedor A"
    assert evidence["condicoes"] == [{"tipo": label, "valor": "30", "aba": None, "linha": 3}]


def test_imports_conditions_only_rows_and_preserves_conflicting_sources(client):
    first = csv([BASE + ";0;", ";" * 11 + "30;5"], extra_columns=";frete;desconto")
    response = compare(client, first, csv([BASE.replace(";25;", ";15;")]))
    assert response.status_code == 200, response.text
    result = response.json()
    assert not result["fornecedores"]
    assert len(result["pendencias"]) == 1
    evidence, = result["documentos_com_condicoes"]
    assert evidence["condicoes"] == [
        {"tipo": "Frete", "valor": "0", "aba": None, "linha": 2},
        {"tipo": "Frete", "valor": "30", "aba": None, "linha": 3},
        {"tipo": "Desconto", "valor": "5", "aba": None, "linha": 3},
    ]


def test_does_not_discard_an_item_without_description(client):
    incomplete = "A;;UN;4;25;Bosch;FX-20;BRL;;;;30"
    first = csv([incomplete], extra_columns=";frete")
    response = compare(client, first, csv([BASE]))
    assert response.status_code == 422
    assert "linha 2" in response.json()["detail"] and "descrição" in response.json()["detail"]


@pytest.mark.parametrize(("document_dates", "line_date", "pending"), [
    (["30/12/2099", "2099-12-30"], "", None),
    (["2001-12-05"], "", "vencida"),
    (["2099-12-30", "2099-12-31"], "", "validades gerais"),
    (["a confirmar"], "", "validades gerais"),
    (["2099-12-30"], "2099-12-31", "diverge"),
])
def test_applies_unambiguous_document_validity_with_original_source(client, document_dates, line_date, pending):
    first = csv([BASE + line_date, *(";" * 10 + value for value in document_dates)])
    response = compare(client, first, csv([BASE.replace(";25;", ";30;")]))
    assert response.status_code == 200, response.text
    result = response.json()
    document, = result["documentos_com_condicoes"]
    assert document["condicoes"] == [
        {"tipo": "Validade", "valor": value, "aba": None, "linha": line}
        for line, value in enumerate(document_dates, 3)
    ]
    if pending:
        assert not result["fornecedores"]
        assert pending in result["pendencias"][0]["motivo"]
    else:
        assert not result["pendencias"]
        assert result["fornecedores"][0]["itens"][0]["oferta"]["validade"] == "2099-12-30"


def test_reports_short_text_cnpj_instead_of_ignoring_it(client):
    first = csv([BASE + ";4252011000110"], extra_columns=";cnpj")
    response = compare(client, first, csv([BASE]))
    assert response.status_code == 422
    assert "linha 2" in response.json()["detail"] and "14 dígitos" in response.json()["detail"]
