"""Fluxo de estoque com arquivos em memória e banco descartável."""
from io import BytesIO

import pytest
from fastapi.testclient import TestClient
from openpyxl import Workbook
from starlette.formparsers import MultiPartParser

from app.api import stock_replenishment_routes
from app.config import Settings
from app.main import create_app
from app.pricing import stock_matching

PATH = "/api/estoque/reposicao"
STOCK_HEADER = "sku;unidade;descricao;estoque_atual;estoque_alvo;custo_referencia\n"
QUOTE_HEADER = "sku;unidade;preco_unitario;estoque_disponivel\n"
TECHNICAL_HEADER = "marca;referencia;ean;aplicacao;embalagem;quantidade_por_embalagem\n"


@pytest.fixture
def client(tmp_path):
    app = create_app(Settings(data_dir=tmp_path))
    with TestClient(app, base_url="http://127.0.0.1:8000", client=("127.0.0.1", 49153)) as connection:
        yield connection


def csv_file(field, name, contents):
    return field, (name, contents.encode("utf-8"), "text/csv")


def xlsx_file(field, name, rows, *, sheet_name="Matriz"):
    workbook = Workbook()
    workbook.active.title = "Outra aba"
    sheet = workbook.create_sheet(sheet_name)
    workbook.active = sheet
    for row in rows:
        sheet.append(row)
    contents = BytesIO()
    workbook.save(contents)
    workbook.close()
    return field, (name, contents.getvalue(), "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")


def test_minimum_cost_respects_stock_and_only_compares_covered_lines(client, tmp_path):
    response = client.post(PATH, data={"fornecedores": ["Fornecedor A", "Fornecedor B"]}, files=[
        csv_file("estoque", "estoque.csv", "\ufeff" + STOCK_HEADER + (
            "001;UN;Cabo de vela;2;12;12,30\n"
            "B;UN;Bucha;0;4;22\n"
            "XYZ;UN;Retentor;0;1;9,00\n"
            "L-4;UN;Arruela;0;1;\n"
            "W;UN;Parafuso;0;1;9,00\n"
            "T;UN;Produto suficiente;6;4;10\n"
        )),
        csv_file("cotacoes", "a.csv", QUOTE_HEADER + "001;UN;7,50;3\nB;UN;11;2\nL-4;UN;2,50;1\n"),
        csv_file("cotacoes", "b.csv", QUOTE_HEADER + "001;UN;8;7\nxyz;UN;0,01;50\nW;CX;0,02;50\n"),
    ])
    assert response.status_code == 200, response.text
    report = response.json()
    assert [item["sku"] for item in report["pr"]["itens"]] == ["001", "B", "XYZ", "L-4", "W"]
    assert report["pr"]["itens"][0]["quantidade"] == 10
    assert (report["pr"]["itens"][0]["arquivo"], report["pr"]["itens"][0]["linha"]) == ("estoque.csv", 2)
    assert report["resumo"] == {
        "itens_pr": 5, "itens_cobertos": 2, "itens_comparaveis": 1, "custo_planejado": "103.00",
        "custo_cesta_comparavel": "78.50", "referencia_cesta_comparavel": "123.00", "economia": "44.50",
    }
    first, second = report["pedidos"]
    assert (first["fornecedor"], first["subtotal"]) == ("Fornecedor A", "47.00")
    first_item = first["itens"][0]
    assert {field: value for field, value in first_item.items() if field != "matching"} == {
        "sku": "001", "sku_fornecedor": "001", "unidade": "UN", "descricao": "Cabo de vela", "quantidade": 3,
        "preco_unitario": "7.50", "subtotal": "22.50", "arquivo": "a.csv", "linha": 2,
    }
    assert (first_item["matching"]["tipo"], first_item["matching"]["status"]) == ("sku_exato", "automatico")
    assert (second["fornecedor"], second["subtotal"], second["itens"][0]["quantidade"]) == ("Fornecedor B", "56.00", 7)
    pending = {item["sku"]: item for item in report["pendencias"]}
    assert pending["B"]["quantidade_pendente"] == 2
    assert "insuficiente" in pending["B"]["motivo"]
    assert "Nenhuma cotação" in pending["XYZ"]["motivo"]
    assert "outra unidade" in pending["W"]["motivo"]
    wrong_unit = pending["W"]["candidatos"][0]["matching"]
    assert wrong_unit["status"] == "bloqueado"
    assert any("Estoque (estoque.csv, linha 6)" in evidence and "unidade informada UN" in evidence
               for evidence in wrong_unit["evidencias"])
    assert any("Oferta (b.csv, linha 4)" in evidence and "unidade informada CX" in evidence
               for evidence in wrong_unit["evidencias"])
    assert "Itens cobertos sem custo de referência: 1." in report["avisos"]
    assert not (tmp_path / "procurement.db").exists()


def test_pr_can_be_calculated_without_quotes(client, monkeypatch):
    calls = 0
    parse = MultiPartParser.parse

    async def count_parse(parser):
        nonlocal calls
        calls += 1
        return await parse(parser)

    monkeypatch.setattr(MultiPartParser, "parse", count_parse)
    stock = csv_file("estoque", "estoque.csv", "sku,unidade,descricao,estoque_atual,estoque_alvo\n010,UN,Cabo,2,5\n")
    response = client.post(PATH, files=[stock])
    assert response.status_code == 200, response.text
    assert calls == 1
    report = response.json()
    assert report["pr"]["itens"][0]["sku"] == "010"
    assert report["pr"]["itens"][0]["custo_referencia"] is None
    assert report["pedidos"] == []
    assert report["pendencias"][0]["quantidade_pendente"] == 3
    assert report["pendencias"][0]["motivo"] == "Cotações ainda não informadas."
    assert report["resumo"]["economia"] is None


def test_xlsx_uses_active_sheet_and_text_identity(client):
    stock = xlsx_file("estoque", "estoque.xlsx", [
        ["sku", "unidade", "descricao", "estoque_atual", "estoque_alvo", "custo_referencia"],
        ["0005", "UN", "Vela", 1, 3, 1.25],
    ])
    offers = xlsx_file("cotacoes", "ofertas.xlsx", [
        ["sku", "unidade", "preco_unitario", "estoque_disponivel"],
        [],
        ["0005", "UN", 1.40, 2],
    ], sheet_name="Saldos")
    response = client.post(PATH, data={"fornecedores": ["Distribuidora"]}, files=[stock, offers])
    assert response.status_code == 200, response.text
    result = response.json()
    assert result["pedidos"][0]["itens"][0]["linha"] == 3
    assert result["pedidos"][0]["itens"][0]["sku"] == "0005"
    requested = result["pr"]["itens"][0]
    assert (requested["arquivo"], requested["nome_arquivo"], requested["aba"], requested["linha"]) == (
        "estoque.xlsx [Matriz]", "estoque.xlsx", "Matriz", 2,
    )
    offer = result["pedidos"][0]["itens"][0]
    assert (offer["arquivo"], offer["nome_arquivo"], offer["aba"], offer["linha"]) == (
        "ofertas.xlsx [Saldos]", "ofertas.xlsx", "Saldos", 3,
    )
    assert (requested["embalagem"], requested["quantidade_por_embalagem"]) == ("avulso", "1")
    assert any("estoque.xlsx [Matriz], linha 2" in evidence and "unidade informada UN" in evidence
               and "unidade normalizada unidade" in evidence and "embalagem avulso, conteúdo 1" in evidence
               for evidence in offer["matching"]["evidencias"])
    assert any("ofertas.xlsx [Saldos], linha 3" in evidence and "unidade informada UN" in evidence
               and "unidade normalizada unidade" in evidence and "embalagem avulso, conteúdo 1" in evidence
               for evidence in offer["matching"]["evidencias"])
    assert result["resumo"]["economia"] == "-0.30"


@pytest.mark.parametrize(("stock_row", "quote_row", "error"), [
    ("A;UN;Peça;0;2;4\nA;UN;Duplicada;0;3;5\n", "A;UN;3;2\n", "repetidos no estoque"),
    ("A;UN;Peça;-1;2;4\n", "A;UN;3;2\n", "estoque_atual"),
    ("A;UN;Peça;0;2;4\n", "A;UN;3;1,5\n", "estoque_disponivel"),
    ("A;UN;Peça;0;2;4\n", "A;UN;-1;2\n", "preco_unitario"),
    ("A;UN;Peça;0;2;4\n", "A;UN;0;2\n", "maior que zero"),
    ("A;UN;Peça;0;2;4\n", "A;UN;3;2\nA;UN;4;3\n", "mais de uma oferta"),
])
def test_invalid_and_ambiguous_rows_are_rejected(client, stock_row, quote_row, error):
    response = client.post(PATH, data={"fornecedores": ["Loja"]}, files=[
        csv_file("estoque", "estoque.csv", STOCK_HEADER + stock_row),
        csv_file("cotacoes", "oferta.csv", QUOTE_HEADER + quote_row),
    ])
    assert response.status_code == 422
    assert error in response.json()["detail"]
    assert "linha" in response.json()["detail"]


def test_supplier_identity_rejects_repeated_offer_across_files(client):
    stock = csv_file("estoque", "estoque.csv", STOCK_HEADER + "A;UN;Peça;0;2;4\n")
    first = csv_file("cotacoes", "original.csv", QUOTE_HEADER + "A;UN;3;1\n")
    duplicate = csv_file("cotacoes", "repetido.csv", QUOTE_HEADER + "A;UN;3;1\n")
    conflicting = csv_file("cotacoes", "conflito.csv", QUOTE_HEADER + "A;UN;4;1\n")
    distinct_suppliers = client.post(PATH, files=[stock, first, duplicate], data={"fornecedores": ["Loja A", "Loja B"]})
    assert distinct_suppliers.status_code == 200, distinct_suppliers.text
    assert not distinct_suppliers.json()["pendencias"]
    assert [order["fornecedor"] for order in distinct_suppliers.json()["pedidos"]] == ["Loja A", "Loja B"]
    same_file = client.post(PATH, files=[stock, first, duplicate], data={"fornecedores": ["Lója A", "LOJA A"]})
    assert same_file.status_code == 422 and "já foi informado" in same_file.json()["detail"]
    same_supplier = client.post(PATH, files=[stock, first, conflicting], data={"fornecedores": ["Lója A", "LOJA A"]})
    assert same_supplier.status_code == 422 and "mais de uma oferta" in same_supplier.json()["detail"]
    assert client.post(PATH, files=[stock, first]).status_code == 422


def test_invalid_files_are_rejected_without_guessing_identity(client):
    stock_columns = ["sku", "unidade", "descricao", "estoque_atual", "estoque_alvo"]
    stock_number = xlsx_file("estoque", "estoque.xlsx", [stock_columns, [5, "UN", "Vela", 0, 2]])
    numeric = client.post(PATH, files=[stock_number])
    assert numeric.status_code == 422 and "sku deve ser texto" in numeric.json()["detail"]
    stock_formula = xlsx_file("estoque", "estoque.xlsx", [stock_columns, ["5", "UN", "Vela", 0, "=1+1"]])
    formula = client.post(PATH, files=[stock_formula])
    assert formula.status_code == 422 and "fórmula" in formula.json()["detail"]
    csv_invalid = client.post(PATH, files={"estoque": ("estoque.csv", b"\xff", "text/csv")})
    assert csv_invalid.status_code == 422 and "UTF-8" in csv_invalid.json()["detail"]
    xlsx_invalid = client.post(PATH, files={"estoque": ("estoque.xlsx", b"texto", "application/octet-stream")})
    assert xlsx_invalid.status_code == 422 and "ilegível" in xlsx_invalid.json()["detail"]


def test_excessive_body_is_rejected_before_multipart_parsing(client, monkeypatch):
    monkeypatch.setattr(stock_replenishment_routes, "MAX_BODY_BYTES", 32)

    async def parse(_):
        pytest.fail("O corpo excessivo chegou ao leitor multipart.")

    monkeypatch.setattr(MultiPartParser, "parse", parse)
    headers = {"Content-Type": "multipart/form-data; boundary=stock"}
    declared = client.post(PATH, headers={**headers, "Content-Length": "100"}, content=b"pequeno")
    assert declared.status_code == 413
    streamed = client.post(PATH, headers=headers, content=iter([b"a" * 20, b"b" * 20]))
    assert streamed.status_code == 413


@pytest.mark.parametrize("headers", [
    {"Origin": "http://127.0.0.1:3000"},
    {"Host": "compras.example"},
    {"X-Forwarded-For": "127.0.0.1"},
])
def test_nonlocal_request_is_denied_before_reading_upload(client, headers):
    def unread_body():
        yield pytest.fail("A requisição proibida começou a transmitir o corpo.")

    response = client.post(
        PATH, headers={**headers, "Content-Type": "multipart/form-data; boundary=stock"}, content=unread_body(),
    )
    assert response.status_code == 403


@pytest.mark.parametrize("field", ["extra", "fornecedores", "cotacoes[]"])
def test_unexpected_multipart_file_is_rejected(client, field):
    stock = csv_file("estoque", "estoque.csv", STOCK_HEADER + "A;UN;Peça;0;2;4\n")
    extra = csv_file(field, "ignorado.csv", QUOTE_HEADER + "A;UN;3;1\n")
    response = client.post(PATH, files=[stock, extra])
    assert response.status_code == 422
    assert "Arquivo inesperado" in response.json()["detail"]


@pytest.mark.parametrize("extra", [
    ("estoque", ("segundo.csv", b"outro arquivo", "text/csv")),
    ("estoque", (None, "texto")),
])
def test_duplicate_stock_parts_are_rejected(client, extra):
    stock = csv_file("estoque", "estoque.csv", STOCK_HEADER + "A;UN;Peça;0;2;4\n")
    response = client.post(PATH, files=[stock, extra])
    assert response.status_code == 422
    assert "uma única parte estoque" in response.json()["detail"]


def technical_stock(rows):
    return csv_file("estoque", "estoque.csv", f"{STOCK_HEADER.rstrip()};{TECHNICAL_HEADER}{rows}")


def technical_quote(filename, rows):
    return csv_file("cotacoes", filename, f"{QUOTE_HEADER.rstrip()};descricao;{TECHNICAL_HEADER}{rows}")


def test_matching_uses_supplier_sku_and_preserves_covered_line_reviews(client):
    stock = technical_stock("INTERNO-001;UN;Cabo de vela Uno;0;2;12;Bosch;FX-20;;;unidade;1\n")
    correct = technical_quote("correto.csv", "FORN-44;UN;8;2;Cabo de vela Uno;Bosch;FX20;;;unidade;1\n")
    blocked = technical_quote("conflito.csv", "INTERNO-001;UN;1;9;Cabo de embreagem Uno;Bosch;FX-20;;;unidade;1\n")
    response = client.post(PATH, files=[stock, correct, blocked], data={"fornecedores": ["A", "B"]})
    assert response.status_code == 200, response.text
    report = response.json()
    assert report["pendencias"] == []
    assert report["resumo"]["economia"] == "8.00"
    item = report["pedidos"][0]["itens"][0]
    assert (item["sku"], item["sku_fornecedor"], item["arquivo"], item["linha"]) == (
        "INTERNO-001", "FORN-44", "correto.csv", 2,
    )
    assert item["matching"]["tipo"] == "marca_referencia"
    assert item["matching"]["status"] == "automatico"
    assert item["matching"]["score"] == 98
    assert any("Bosch".lower() in evidence.lower() and "fx-20" in evidence.lower()
               for evidence in item["matching"]["evidencias"])
    assert report["revisoes"][0]["sku"] == "INTERNO-001"
    candidate = report["revisoes"][0]["candidatos"][0]
    assert (candidate["fornecedor"], candidate["sku"], candidate["arquivo"], candidate["linha"]) == (
        "B", "INTERNO-001", "conflito.csv", 2,
    )
    assert candidate["matching"]["status"] == "bloqueado"
    assert any("Família" in reason for reason in candidate["matching"]["bloqueios"])
    assert any("estoque.csv, linha 2" in evidence and "embalagem" in evidence
               for evidence in candidate["matching"]["evidencias"])
    assert any("conflito.csv, linha 2" in evidence and "embalagem" in evidence
               for evidence in candidate["matching"]["evidencias"])


@pytest.mark.parametrize(("pack", "status"), [("unidade;1", "automatico"), (";", "revisao")])
def test_gtin_needs_explicit_presentation_for_different_skus(client, pack, status):
    stock = technical_stock("INTERNO;UN;Cabo de vela Uno;0;2;12;;;4006381333931;;unidade;1\n")
    quote = technical_quote("oferta.csv", f"FORN;UN;8;2;Cabo de vela Uno;;;4006381333931;;{pack}\n")
    response = client.post(PATH, files=[stock, quote], data={"fornecedores": ["A"]})
    assert response.status_code == 200, response.text
    report = response.json()
    if status == "automatico":
        candidate = report["pedidos"][0]["itens"][0]
        assert report["pendencias"] == []
    else:
        candidate = report["pendencias"][0]["candidatos"][0]
        assert report["pedidos"] == []
        assert any("embalagem" in reason for reason in candidate["matching"]["bloqueios"])
    assert candidate["matching"]["status"] == status
    assert candidate["matching"]["tipo"] == "ean"


@pytest.mark.parametrize(("description", "brand", "ref", "pack", "status", "reason"), [
    ("Cabo de vela Uno traseiro", "Bosch", "FX-20", "unidade;1", "revisao", "posição"),
    ("Cabo de vela Uno", "NGK", "FX-20", "unidade;1", "bloqueado", "Marca"),
    ("Cabo de vela Uno", "Bosch", "FX-25", "unidade;1", "bloqueado", "Referência"),
    ("Cabo de vela Uno", "Bosch", "FX-20", "caixa;2", "bloqueado", "Embalagem"),
])
def test_exact_sku_cannot_override_partial_or_conflicting_evidence(client, description, brand, ref, pack, status, reason):
    stock = technical_stock("INTERNO;UN;Cabo de vela Uno;0;2;12;Bosch;FX-20;;;unidade;1\n")
    quote = technical_quote("oferta.csv", f"INTERNO;UN;8;2;{description};{brand};{ref};;;{pack}\n")
    response = client.post(PATH, files=[stock, quote], data={"fornecedores": ["A"]})
    assert response.status_code == 200, response.text
    report = response.json()
    assert report["pedidos"] == []
    match = report["pendencias"][0]["candidatos"][0]["matching"]
    assert (match["tipo"], match["status"]) == ("sku_exato", status)
    assert any(reason in message for message in match["bloqueios"])


def test_weak_candidates_are_filtered_and_application_or_reference_alone_need_review(client):
    stock = technical_stock("INTERNO;UN;Cabo de embreagem Uno;0;2;12;;FX-20;;Fiat Uno 2010;unidade;1\n")
    quote = technical_quote("oferta.csv", (
        "RUIDO;UN;8;2;Cabo de vela Uno;;;;;unidade;1\n"
        "APLICACAO;UN;8;2;Cabo de vela Uno;;;;Fiat Uno 2010;unidade;1\n"
        "REFERENCIA;UN;8;2;Cabo de vela Uno;;FX20;;;unidade;1\n"
        "TEXTO;UN;8;2;Cabo de embreagem Uno;;;;;unidade;1\n"
    ))
    response = client.post(PATH, files=[stock, quote], data={"fornecedores": ["A"]})
    assert response.status_code == 200, response.text
    report = response.json()
    assert report["pedidos"] == []
    candidates = {candidate["sku"]: candidate["matching"] for candidate in report["pendencias"][0]["candidatos"]}
    assert set(candidates) == {"APLICACAO", "REFERENCIA", "TEXTO"}
    assert candidates["TEXTO"]["status"] == "revisao"
    assert all(match["tipo"] == "candidato" for match in candidates.values())
    assert any("Aplicação em comum" in evidence for evidence in candidates["APLICACAO"]["evidencias"])
    assert any("Referência compartilhada" in evidence for evidence in candidates["REFERENCIA"]["evidencias"])


def test_same_offer_for_two_stock_items_requires_review(client):
    stock = technical_stock(
        "A;UN;Cabo de vela Uno;0;2;12;Bosch;FX-20;;;unidade;1\n"
        "B;UN;Cabo de vela Uno;0;2;12;Bosch;FX-20;;;unidade;1\n"
    )
    quote = technical_quote("oferta.csv", "FORN;UN;8;4;Cabo de vela Uno;Bosch;FX20;;;unidade;1\n")
    response = client.post(PATH, files=[stock, quote], data={"fornecedores": ["A"]})
    assert response.status_code == 200, response.text
    report = response.json()
    assert report["pedidos"] == []
    assert [item["sku"] for item in report["pendencias"]] == ["A", "B"]
    for item in report["pendencias"]:
        match = item["candidatos"][0]["matching"]
        assert match["status"] == "bloqueado"
        assert any("mais de uma linha da PR" in reason for reason in match["bloqueios"])


def test_sku_of_another_inventory_item_stays_reserved_even_without_demand(client):
    stock = technical_stock(
        "A;UN;Cabo de vela Uno;0;2;12;Bosch;FX-20;;;unidade;1\n"
        "B;UN;Cabo de vela Uno;3;2;12;Bosch;FX-20;;;unidade;1\n"
    )
    quote = technical_quote("oferta.csv", "B;UN;8;4;Cabo de vela Uno;Bosch;FX20;;;unidade;1\n")
    response = client.post(PATH, files=[stock, quote], data={"fornecedores": ["A"]})
    assert response.status_code == 200, response.text
    report = response.json()
    assert report["pedidos"] == []
    assert [item["sku"] for item in report["pr"]["itens"]] == ["A"]
    match = report["pendencias"][0]["candidatos"][0]["matching"]
    assert match["status"] == "bloqueado"
    assert any("já pertence a outro item" in reason for reason in match["bloqueios"])


def test_aliases_for_same_supplier_balance_block_the_entire_component(client):
    stock = technical_stock("A;UN;Cabo de vela Uno;0;2;12;Bosch;FX-20;;;unidade;1\n")
    quote = technical_quote("oferta.csv", (
        "X;UN;8;1;Cabo de vela Uno;Bosch;FX-20;;;unidade;1\n"
        "Y;UN;8;1;Cabo de vela Uno;Bosch;FX20;4006381333931;;unidade;1\n"
        "Z;UN;8;1;Cabo de vela Uno;;;4006381333931;;unidade;1\n"
        "Q;UN;8;1;Cabo de vela Uno;Bosch;FX-20;;;unidade;1\n"
    ))
    response = client.post(PATH, files=[stock, quote], data={"fornecedores": ["A"]})
    assert response.status_code == 200, response.text
    report = response.json()
    assert report["pedidos"] == []
    candidates = report["pendencias"][0]["candidatos"]
    assert len(candidates) == 4
    for candidate in candidates:
        match = candidate["matching"]
        assert match["status"] == "bloqueado"
        assert any("compartilhar o saldo" in reason and "outros 1 registros" in reason
                   for reason in match["bloqueios"])


def test_high_fanout_strong_key_never_allocates_a_truncated_subset(client, monkeypatch):
    monkeypatch.setattr(stock_matching, "MAX_STRONG_CANDIDATES", 1)
    stock = technical_stock("A;UN;Cabo de vela Uno;0;2;12;Bosch;FX-20;;;unidade;1\n")
    first = technical_quote("a.csv", "X;UN;8;1;Cabo de vela Uno;Bosch;FX-20;;;unidade;1\n")
    second = technical_quote("b.csv", "Y;UN;8;1;Cabo de vela Uno;Bosch;FX-20;;;unidade;1\n")
    response = client.post(PATH, files=[stock, first, second], data={"fornecedores": ["A", "B"]})
    assert response.status_code == 200, response.text
    report = response.json()
    assert report["pedidos"] == []
    assert all(
        candidate["matching"]["status"] == "bloqueado"
        and any("muitas ofertas" in reason for reason in candidate["matching"]["bloqueios"])
        for candidate in report["pendencias"][0]["candidatos"]
    )


@pytest.mark.parametrize(("description", "pack", "count", "position", "reason"), [
    ("Cabo de vela Uno dianteiro", "unidade", "1", "traseiro", "coluna posicao informa traseiro"),
    ("Cabo de vela Uno caixa com 10 unidades", "caixa", "1", "", "Conteúdo da embalagem divergente"),
    ("Cabo de vela Uno", "caixa com 10 unidades", "1", "", "Conteúdo da embalagem divergente"),
])
def test_one_row_cannot_override_conflicting_technical_or_package_content(client, description, pack, count, position, reason):
    stock = technical_stock(f"A;UN;Cabo de vela Uno;0;2;12;Bosch;FX-20;;;{pack.split()[0]};{count}\n")
    row = f"A;UN;8;4;{description};Bosch;FX-20;;;{pack};{count};{position}\n"
    quote = csv_file("cotacoes", "oferta.csv", (
        f"{QUOTE_HEADER.rstrip()};descricao;{TECHNICAL_HEADER.rstrip()};posicao\n{row}"
    ))
    response = client.post(PATH, files=[stock, quote], data={"fornecedores": ["A"]})
    assert response.status_code == 200, response.text
    report = response.json()
    assert report["pedidos"] == []
    match = report["pendencias"][0]["candidatos"][0]["matching"]
    assert match["status"] == "bloqueado"
    assert any(reason in message and "oferta.csv, linha 2" in message for message in match["bloqueios"])


@pytest.mark.parametrize(("car_in_description", "stated", "block"), [
    ("Fiat Uno 2010", "Fiat Uno 2018", True),
    ("Fiat Uno 2010-2014", "Fiat Uno 2018", True),
    ("Fiat Uno 2010-2020", "Fiat Uno 2018", False),
    ("Honda CG 150 2010-2013", "Honda CG 150 2018-2020", True),
    ("Honda CG 150 2018-2020", "Yamaha Fazer 150 2018-2020", True),
])
def test_vehicle_column_cannot_replace_disjoint_application_in_description(client, car_in_description, stated, block):
    stock = technical_stock(f"A;UN;Cabo de vela {stated};0;2;12;Bosch;FX-20;;{stated};unidade;1\n")
    quote = technical_quote("oferta.csv", f"A;UN;8;4;Cabo de vela {car_in_description};Bosch;FX-20;;{stated};unidade;1\n")
    response = client.post(PATH, files=[stock, quote], data={"fornecedores": ["A"]})
    assert response.status_code == 200, response.text
    report = response.json()
    if block:
        assert report["pedidos"] == []
        match = report["pendencias"][0]["candidatos"][0]["matching"]
        assert match["status"] == "bloqueado"
        assert any("aplicação veicular da descrição" in reason and "oferta.csv, linha 2" in reason
                   for reason in match["bloqueios"])
    else:
        assert report["pedidos"][0]["itens"][0]["matching"]["status"] == "automatico"


@pytest.mark.parametrize("pack", ["UNIDADE", "Avulso"])
def test_explicit_loose_pack_rejects_non_unit_contents(client, pack):
    stock = technical_stock(f"A;UN;Cabo de vela Uno;0;2;12;Bosch;FX-20;;;{pack};2\n")
    quote = technical_quote("oferta.csv", f"A;UN;8;4;Cabo de vela Uno;Bosch;FX-20;;;{pack};2\n")
    response = client.post(PATH, files=[stock, quote], data={"fornecedores": ["A"]})
    assert response.status_code == 200, response.text
    report = response.json()
    assert report["pedidos"] == []
    match = report["pendencias"][0]["candidatos"][0]["matching"]
    assert match["status"] == "bloqueado"
    assert sum("exige conteúdo 1" in reason for reason in match["bloqueios"]) == 2


def test_limited_weak_index_reports_omitted_terms_without_claiming_absence(client, monkeypatch):
    monkeypatch.setattr(stock_matching, "MAX_WEAK_POSTINGS", 1)
    stock = technical_stock("A;UN;Cabo de vela Uno;0;2;12;;;;;unidade;1\n")
    quote = technical_quote("oferta.csv", (
        "B;UN;8;4;Cabo de vela Uno;;;;;unidade;1\n"
        "C;UN;8;4;Cabo de vela Uno;;;;;unidade;1\n"
    ))
    response = client.post(PATH, files=[stock, quote], data={"fornecedores": ["A"]})
    assert response.status_code == 200, response.text
    report = response.json()
    assert report["pedidos"] == []
    assert report["pendencias"][0]["candidatos"] == []
    assert "recorte analisado" in report["pendencias"][0]["motivo"]
    assert report["pr"]["itens"][0]["busca_limitada"]
    assert any("busca de candidatos foi limitada para A (UN)" in note for note in report["avisos"])


def test_limited_search_identifies_even_fully_covered_sku(client, monkeypatch):
    monkeypatch.setattr(stock_matching, "MAX_WEAK_POSTINGS", 1)
    stock = technical_stock("A;UN;Cabo de vela Uno;0;2;12;;;;;unidade;1\n")
    quote = technical_quote("oferta.csv", (
        "A;UN;8;4;Cabo de vela Uno;;;;;unidade;1\n"
        "B;UN;8;4;Cabo de vela Uno;;;;;unidade;1\n"
    ))
    response = client.post(PATH, files=[stock, quote], data={"fornecedores": ["A"]})
    assert response.status_code == 200, response.text
    report = response.json()
    assert report["pendencias"] == []
    assert report["pedidos"][0]["itens"][0]["sku"] == "A"
    assert report["pr"]["itens"][0]["busca_limitada"]
    assert any("busca de candidatos foi limitada para A (UN)" in note for note in report["avisos"])


def test_limited_weak_top_n_is_reported(client, monkeypatch):
    original = stock_matching.StockMatchIndex.candidates
    monkeypatch.setattr(stock_matching.StockMatchIndex, "candidates", lambda index, line, _: original(index, line, 1))
    stock = technical_stock("A;UN;Cabo de vela Uno;0;2;12;;;;;unidade;1\n")
    quote = technical_quote("oferta.csv", (
        "B;UN;8;4;Cabo de vela Uno;;;;;unidade;1\n"
        "C;UN;8;4;Cabo de vela Uno;;;;;unidade;1\n"
    ))
    response = client.post(PATH, files=[stock, quote], data={"fornecedores": ["A"]})
    assert response.status_code == 200, response.text
    report = response.json()
    assert report["pedidos"] == []
    assert len(report["pendencias"][0]["candidatos"]) == 1
    assert any("busca de candidatos foi limitada" in note for note in report["avisos"])
