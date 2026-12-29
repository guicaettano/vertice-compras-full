"""Fluxo de ingestão, revisão, catálogo, persistência e exportação."""
from io import BytesIO
from pathlib import Path

from fastapi.testclient import TestClient
from openpyxl import load_workbook
from pdfplumber import open as open_pdf

from app.config import Settings
from app.main import create_app
from examples.seed import migrate, quotation_pdf, sample_pdfs


def test_workflow(tmp_path: Path) -> None:
    settings = Settings(data_dir=tmp_path)
    migrate(settings)
    with TestClient(create_app(settings)) as client:
        schema = client.get("/openapi.json").json()
        upload_route = schema["paths"]["/cotacoes/upload"]["post"]
        reference = upload_route["requestBody"]["content"]["multipart/form-data"]["schema"]["$ref"]
        fields = schema["components"]["schemas"][reference.rsplit("/", 1)[-1]]["properties"]
        assert fields["arquivos"]["items"]["format"] == "binary"
        uploaded = client.post("/cotacoes/upload", files=sample_pdfs())
        assert uploaded.status_code == 201, uploaded.text
        batch = uploaded.json()["id"]
        route = f"/cotacoes/{batch}"
        assert len(client.get(route + "/itens").json()) == 6
        assert client.post(route + "/processar").json()["status"] == "PROCESSADA"
        result = client.get(route + "/resultado").json()
        chosen = result["recomendacoes"][0]
        assert chosen["melhor_fornecedor"] == "Distribuidora Vale"
        assert chosen["melhor_preco_unitario"] == "0.598"
        assert len(chosen["alternativas"]) == 2
        pending = client.get(route + "/correspondencias", params={"pendentes": True}).json()
        assert pending
        match = pending[0]["id"]
        decision = {"decisao": "rejeitar", "revisado_por": "compras", "nota": "Especificação divergente"}
        assert client.post(f"/matching/{match}/revisar", json=decision).json()["status"] == "REJEITADO"
        assert client.post(f"/matching/{match}/revisar", json=decision).status_code == 200
        assert client.post(route + "/processar").status_code == 200
        catalog = client.get("/itens-canonicos").json()
        assert len(catalog[0]["aliases"]) == 2
        assert len(catalog[0]["estatisticas_precos"]) == 2
        assert len(client.get(f"/itens-canonicos/{catalog[0]['id']}/historico").json()) == 2
        content = client.get(f"/relatorios/{batch}/excel")
        workbook = load_workbook(BytesIO(content.content), data_only=True)
        assert workbook.sheetnames == ["Resultado", "Comparação por item", "Revisão humana", "Auditoria"]
        assert workbook["Comparação por item"].max_row == 7
        assert workbook["Resultado"]["D2"].value == 0.598
        assert "REJEITADO" in [cell.value for cell in workbook["Auditoria"]["A"]]

        offers = client.get(route + "/resultado").json()["ofertas"]
        left = offers[0]
        right = next(offer for offer in offers if offer["fornecedor_id"] != left["fornecedor_id"])
        path = f"/relatorios/{batch}/pares-manuais/pdf"
        pair = {"oferta_a_id": left["item_id"], "oferta_b_id": right["item_id"],
                "observacao": "Referência & aplicação <conferir>"}
        response = client.post(path, json={"pares": [pair]})
        assert response.status_code == 200
        assert response.headers["content-type"] == "application/pdf"
        with open_pdf(BytesIO(response.content)) as document:
            shown = document.pages[0].extract_text()
        assert left["codigo"] in shown and right["codigo"] in shown
        assert "Referência & aplicação <conferir>" in shown
        reversed_pair = {"oferta_a_id": right["item_id"], "oferta_b_id": left["item_id"]}
        assert client.post(path, json={"pares": [pair, reversed_pair]}).status_code == 422


def test_bad_pdf_and_manual_mapping(tmp_path: Path) -> None:
    settings = Settings(data_dir=tmp_path)
    migrate(settings)
    with TestClient(create_app(settings)) as client:
        response = client.post("/cotacoes/upload", files=[("arquivos", ("ruim.pdf", b"invalido", "application/pdf"))])
        quote = response.json()["cotacoes"][0]
        assert quote["status"] == "FALHA_EXTRACAO"
        invalid = client.post(f"/cotacoes/{quote['id']}/mapeamento", json={"colunas": {"descricao": -1}})
        assert invalid.status_code == 422


def test_approve_and_capture_training_label(tmp_path: Path) -> None:
    from sqlalchemy import select

    from app.models.entities import TrainingLabel

    settings = Settings(data_dir=tmp_path)
    migrate(settings)
    application = create_app(settings)
    with TestClient(application) as client:
        upload = client.post("/cotacoes/upload", files=sample_pdfs()).json()
        quote = upload["cotacoes"][0]["id"]
        remap = client.post(f"/cotacoes/{quote}/mapeamento", json={
            "colunas": {"codigo": 0, "descricao": 1, "unidade": 2, "quantidade": 3,
                        "preco_unitario": 4, "marca": 5, "referencia": 6}, "primeiras_linhas": 1,
            "correcoes": {"1:2": {"preco_unitario": "32,91"}},
        })
        assert remap.status_code == 200, remap.text
        route = f"/cotacoes/{upload['id']}"
        line = next(row["dados"] for row in client.get(route + "/itens").json()
                    if row["dados"]["original"]["codigo"] == "A-10")
        assert line["original"]["preco_unitario"] == "R$ 32,90"
        assert line["preco_original"] == "32.91"
        client.post(route + "/processar").raise_for_status()
        rows = client.get(route + "/correspondencias", params={"pendentes": True}).json()
        pending = next(row for row in rows if "material" in row["dados"]["evidencias"]["divergencias"])
        response = client.post(f"/matching/{pending['id']}/revisar", json={
            "decisao": "aprovar", "revisado_por": "compras", "nota": "Fabricante confirmou inox nas duas ofertas",
        })
        assert response.status_code == 200, response.text
        assert response.json()["status"] == "APROVADO"
        assert len(client.get(route + "/resultado").json()["recomendacoes"]) == 2
        with application.state.database.transaction() as session:
            label = session.scalar(select(TrainingLabel))
            assert label.target == 1 and label.usuario == "compras"


def test_confirm_same_complete_set(tmp_path: Path) -> None:
    settings = Settings(data_dir=tmp_path)
    migrate(settings)
    entries = [
        ("Pellegrino", ["A1", "Jg junta sem borracha", "JG", "2", "R$ 21,31", "Vedamotors", "VS05700000140"],
         ["A2", "Cimento saco 50kg", "SC", "2", "R$ 34,00", "Terra", "CP-50"]),
        ("Real Duas Rodas", ["B1", "Junta motor", "UN", "2", "R$ 21,65", "Vedamotors", "VS05700000140"],
         ["B2", "Cimento saco 50kg", "SC", "2", "R$ 33,00", "Terra", "CP-50"]),
    ]
    files = [("arquivos", (f"lote-{i}.pdf", quotation_pdf(vendor, [gaskets, cement]), "application/pdf"))
             for i, (vendor, gaskets, cement) in enumerate(entries)]
    with TestClient(create_app(settings)) as client:
        upload = client.post("/cotacoes/upload", files=files)
        upload.raise_for_status()
        route = f"/cotacoes/{upload.json()['id']}"
        client.post(route + "/processar").raise_for_status()
        pending = client.get(route + "/correspondencias", params={"pendentes": True}).json()
        match = next(pair for pair in pending if "referencia" in pair["dados"]["evidencias"]["identificadores"])
        review_url = f"/matching/{match['id']}/revisar"
        approval = {"decisao": "aprovar", "revisado_por": "compras", "nota": "Mesmo jogo confirmado"}
        assert client.post(review_url, json=approval).status_code == 409
        assert client.post(review_url, json={**approval, "apresentacao_confirmada": "kit"}).status_code == 409
        approved = client.post(review_url, json={**approval, "apresentacao_confirmada": "jogo"})
        assert approved.status_code == 200, approved.text
        assert approved.json()["status"] == "APROVADO"
        assert approved.json()["dados"]["evidencias"]["divergencias"] == {}
        items = client.get(route + "/itens").json()
        corrected = [row["dados"] for row in items if row["id"] in {match["item_a_id"], match["item_b_id"]}]
        assert {row["original"]["unidade"] for row in corrected} == {"JG", "UN"}
        assert all(row["embalagem"] == "jogo" and row["quantidade_por_embalagem"] == "1" for row in corrected)
        recs = client.get(route + "/resultado").json()["recomendacoes"]
        assert len(recs) == 2
        gaskets = next(row for row in recs if row["unidade"] == "jogo")
        assert gaskets["melhor_fornecedor"] == "Pellegrino"
        assert gaskets["melhor_preco_unitario"] == "21.31"
