"""Valida o fluxo interno de reposição com PDFs e banco descartáveis."""
from io import BytesIO
from pathlib import Path
from uuid import uuid4

import pytest
from alembic import command
from alembic.config import Config
from fastapi.testclient import TestClient
from reportlab.lib.colors import black
from reportlab.pdfgen.canvas import Canvas
from reportlab.platypus import Table
from sqlalchemy import inspect, text

from app.config import ROOT, Settings
from app.ingestion.pdf_extractor import Extracted
from app.main import create_app
from app.models.entities import ReplenishmentEvent, Supplier
from app.models.schemas import ItemData, RawItem, Terms
from app.pricing.quick_purchase import Offer, Quote
from app.replenishment import duplicate_stock_blocks
from examples.seed import quotation_pdf

BASE = "/api/reposicoes"
CNPJ = "12345678000195"
OTHER_CNPJ = "11222333000181"
LOCAL = {"base_url": "http://127.0.0.1:8000", "client": ("127.0.0.1", 49152)}


@pytest.fixture
def replenishment_app(tmp_path: Path):
    app = create_app(Settings(data_dir=tmp_path))
    db = app.state.database
    config = Config(str(ROOT / "alembic.ini"))
    config.set_main_option("script_location", str(ROOT / "migrations"))
    with db.engine.begin() as connection:
        config.attributes["connection"] = connection
        command.upgrade(config, "0002")
    with db.transaction(write=True) as session:
        session.add(Supplier(id="legado", nome="Fornecedor antigo", chave_nome="fornecedor antigo"))
    with db.engine.begin() as connection:
        config.attributes["connection"] = connection
        command.upgrade(config, "head")
    with TestClient(app, **LOCAL) as client:
        yield client, db, config


def solicitation() -> dict:
    return {"id": uuid4().hex, "loja": "Loja teste", "autor": "Operador",
            "lista": "2 Cabo de vela Uno Fire Bosch FX-20\n1 Bucha da bandeja Uno Axios AX-10"}


def add_supplier(client: TestClient, cnpj: str = CNPJ, name: str = "Fornecedor A"):
    return client.post(BASE + "/fornecedores", json={"cnpj": cnpj, "nome": name})


def send_quote(client: TestClient, path: str, version: int, pdf: bytes, **fields):
    return client.post(path + "/propostas", data={
        "versao": str(version), "autor": "Operador", "fornecedores_cnpj": CNPJ, **fields,
    }, files={"cotacoes": ("cotação A.pdf", pdf, "application/pdf")})


def action(client: TestClient, path: str, kind: str, version: int, **fields):
    return client.post(path + "/eventos", json={"tipo": kind, "versao": version, "autor": "Operador", **fields})


def quote_pdf(
    reference: str = "FX-20", price: str = "R$ 41,90", supplier: str = "Fornecedor A",
    issuer_cnpj: str | None = CNPJ, sku: str = "A-111",
) -> bytes:
    if issuer_cnpj:
        supplier += "<br/>CNPJ do fornecedor: " + issuer_cnpj
    return quotation_pdf(supplier, [[sku, "Cabo de vela Uno Fire", "UN", "4", price, "Bosch", reference]])


def approval(proposal: dict, **overrides) -> dict:
    return {
        "proposta_id": proposal["id"], "aprovador": "Compradora da loja",
        "condicoes_aprovadas": "R$ 83,80, retirada em dois dias, incluindo impostos.",
        "nota": "Resposta da loja por e-mail em 9/12.",
        "condicoes_conferidas": True, "ciente_das_pendencias": True, **overrides,
    }


def test_replenishment_lifecycle_preserves_original_evidence(replenishment_app):
    client, db, _ = replenishment_app
    assert client.get("/reposicoes").status_code == 200
    assert 'href="/reposicoes"' in client.get("/").text
    assert add_supplier(client).status_code == 201
    payload = solicitation()
    path = f"{BASE}/{payload['id']}"
    created = client.post(BASE, json=payload)
    assert created.status_code == 201, created.text
    assert created.json()["status"] == "recebida"
    assert client.post(BASE, json=payload).status_code == 200
    assert client.post(BASE, json={**payload, "loja": "Outra loja"}).status_code == 409
    assert client.post(BASE, json={**payload, "id": uuid4().hex, "lista": "linha inválida"}).status_code == 422
    assert send_quote(client, path, 1, quote_pdf()).status_code == 409
    assert action(client, path, "confirmar_pedidos", 1, nota="Antecipado").status_code == 409
    assert action(client, path, "iniciar_cotacao", 1).json()["status"] == "em_cotacao"
    assert action(client, path, "iniciar_cotacao", 1).status_code == 409
    assert action(client, path, "registrar_contato", 2).status_code == 422
    assert action(client, path, "registrar_contato", 2, nota="Cotação pedida ao fornecedor A.").status_code == 200
    assert send_quote(client, path, 3, quote_pdf(), autor="  ").status_code == 422
    quoted_pdf = quote_pdf()
    response = send_quote(client, path, 3, quoted_pdf)
    assert response.status_code == 200, response.text
    prepared = response.json()
    assert (prepared["status"], prepared["versao"]) == ("proposta_pronta", 4)
    proposal = prepared["proposta"]
    report = proposal["relatorio"]
    assert report["totais_pecas"] == {"BRL": "83.80"}
    assert report["pedidos"][0]["fornecedor_cnpj"] == CNPJ
    assert report["pedidos"][0]["itens"][0]["pagina"] == 1
    assert report["pendencias"][0]["item"] == 2
    source, = proposal["fontes"]
    assert source["fornecedor_cnpj"] == CNPJ
    assert source["cnpj_evidencia"] == {"cnpj": CNPJ, "pagina": 1, "rotulo": "CNPJ do fornecedor"}
    document = client.get(f"{path}/propostas/{proposal['id']}/fontes/{source['id']}")
    assert document.content == quoted_pdf
    assert "cota%C3%A7%C3%A3o%20A.pdf" in document.headers["content-disposition"]
    assert client.get(f"{BASE}/{uuid4().hex}/propostas/{proposal['id']}/fontes/{source['id']}").status_code == 404
    assert client.get(f"{path}/propostas/{proposal['id']}/fontes/{uuid4().hex}").status_code == 404
    assert client.get(path).json() == prepared
    assert action(client, path, "aprovar_proposta", 4, proposta_id=proposal["id"]).status_code == 422
    pending = action(client, path, "aprovar_proposta", 4, **approval(proposal, ciente_das_pendencias=False))
    assert pending.status_code == 422
    assert "pendentes" in pending.json()["detail"]
    approved = action(client, path, "aprovar_proposta", 4, **approval(proposal))
    assert approved.json()["status"] == "aprovada"
    event = approved.json()["historico"][0]
    assert event["proposta_aprovada_id"] == proposal["id"]
    assert event["autor"] == "Operador"
    assert event["aprovacao"] == {
        "aprovador": "Compradora da loja",
        "condicoes_aprovadas": "R$ 83,80, retirada em dois dias, incluindo impostos.",
        "condicoes_conferidas": True, "ciente_das_pendencias": True,
    }
    assert send_quote(client, path, 5, quote_pdf()).status_code == 409
    assert action(client, path, "registrar_entrega", 5, nota="Entrega antecipada").status_code == 409
    assert action(client, path, "confirmar_pedidos", 5, nota="Fornecedor A confirmou pedido 102.").status_code == 200
    assert action(client, path, "invalidar_aprovacao", 6, nota="Fora de etapa.").status_code == 409
    assert action(client, path, "registrar_entrega", 6, nota="Pedido 102 conferido.").status_code == 200
    assert client.get(BASE).json()[0]["status"] == "entregue"
    with TestClient(create_app(Settings(data_dir=Path(db.engine.url.database).parent)), **LOCAL) as restarted:
        loaded = restarted.get(path).json()
        assert loaded["status"] == "entregue"
        assert len(loaded["historico"]) == 7
        assert loaded["proposta"] == proposal
    with db.transaction() as session:
        assert session.get(Supplier, "legado").nome == "Fornecedor antigo"


def test_replenishment_rejects_empty_and_superseded_proposals(replenishment_app):
    client, _, _ = replenishment_app
    assert add_supplier(client).status_code == 201
    payload = solicitation()
    path = f"{BASE}/{payload['id']}"
    assert client.post(BASE, json=payload).status_code == 201
    assert action(client, path, "iniciar_cotacao", 1).status_code == 200
    mismatch = send_quote(client, path, 2, quote_pdf(reference="FX-99")).json()["proposta"]
    assert mismatch["relatorio"]["pedidos"] == []
    assert len(mismatch["relatorio"]["pendencias"]) == 2
    assert action(client, path, "aprovar_proposta", 3, **approval(mismatch)).status_code == 409
    reopened = action(client, path, "reabrir_cotacao", 3, nota="Solicitada cotação com referência FX-20.")
    assert reopened.json()["status"] == "em_cotacao"
    assert reopened.json()["proposta"] is None
    assert client.get(f"{path}/propostas/{mismatch['id']}").json() == mismatch
    current = send_quote(client, path, 4, quote_pdf()).json()["proposta"]
    assert current["id"] != mismatch["id"]
    assert action(client, path, "aprovar_proposta", 4, **approval(current)).status_code == 409
    assert action(client, path, "aprovar_proposta", 5, **approval(mismatch)).status_code == 409
    assert action(client, path, "aprovar_proposta", 5, **approval(current, proposta_id=None)).status_code == 409
    assert client.get(path).json()["proposta"] == current


def test_invalidation_requires_fresh_proposal_and_approval(replenishment_app):
    client, _, _ = replenishment_app
    assert add_supplier(client).status_code == 201
    payload = solicitation()
    path = f"{BASE}/{payload['id']}"
    assert client.post(BASE, json=payload).status_code == 201
    assert action(client, path, "iniciar_cotacao", 1).status_code == 200
    previous = send_quote(client, path, 2, quote_pdf()).json()["proposta"]
    assert action(client, path, "aprovar_proposta", 3, **approval(previous)).status_code == 200
    assert action(client, path, "invalidar_aprovacao", 4).status_code == 422
    reopened = action(client, path, "invalidar_aprovacao", 4, nota="Fornecedor alterou o prazo.")
    assert reopened.json()["status"] == "em_cotacao"
    assert reopened.json()["proposta"] is None
    invalidation = reopened.json()["historico"][0]
    assert invalidation["proposta_aprovada_id"] == previous["id"]
    assert invalidation["nota"] == "Fornecedor alterou o prazo."
    assert action(client, path, "confirmar_pedidos", 5, nota="Pedido antigo.").status_code == 409
    current = send_quote(client, path, 5, quote_pdf(price="R$ 40,00")).json()["proposta"]
    assert action(client, path, "aprovar_proposta", 6, **approval(previous)).status_code == 409
    assert action(client, path, "confirmar_pedidos", 6, nota="Sem aprovação.").status_code == 409
    assert action(client, path, "aprovar_proposta", 6, **approval(current)).status_code == 200
    assert action(client, path, "confirmar_pedidos", 7, nota="Pedido novo confirmado.").status_code == 200


def test_replenishments_require_direct_loopback(replenishment_app):
    client, _, _ = replenishment_app
    for route in ("/reposicoes", BASE, BASE + "/fornecedores"):
        assert client.get(route).status_code == 200
        assert client.get(route, headers={"Host": "compras.example"}).status_code == 403
        assert client.get(route, headers={"Forwarded": "for=198.51.100.1"}).status_code == 403
        assert client.get(route, headers={"X-Forwarded-For": "127.0.0.1"}).status_code == 403
        assert client.get(route, headers={"X-Forwarded-Host": "127.0.0.1"}).status_code == 403
    assert client.post(BASE, json=solicitation(), headers={"X-Real-IP": "127.0.0.1"}).status_code == 403
    with TestClient(client.app, base_url=LOCAL["base_url"], client=("198.51.100.1", 49153)) as remote:
        for route in ("/reposicoes", BASE, BASE + "/fornecedores"):
            assert remote.get(route).status_code == 403
        assert remote.get("/compra-rapida").status_code == 200
    with TestClient(client.app, base_url="http://[::1]:8000", client=("::1", 49154)) as ipv6:
        assert ipv6.get("/reposicoes").status_code == 200
        assert ipv6.get(BASE).status_code == 200


def test_supplier_identity_deduplicates_aliases_and_rejects_mismatched_source(replenishment_app):
    client, _, _ = replenishment_app
    assert client.get(BASE + "/fornecedores").json() == []
    assert add_supplier(client, "12.345.678/0001-00").status_code == 422
    assert add_supplier(client, "12.345.678/0001-95").status_code == 201
    alias = add_supplier(client, CNPJ, "Outro nome do mesmo fornecedor")
    assert alias.status_code == 200
    assert alias.json() == {"cnpj": CNPJ, "nome": "Fornecedor A"}
    alphanumeric = add_supplier(client, "12.abc.345/01de-35", "Fornecedor alfanumérico")
    assert alphanumeric.status_code == 201
    assert alphanumeric.json()["cnpj"] == "12ABC34501DE35"
    payload = {**solicitation(), "lista": "3 Cabo de vela Uno Fire Bosch FX-20\n3 Cabo de vela Uno Fire Bosch FX-20"}
    path = f"{BASE}/{payload['id']}"
    assert client.post(BASE, json=payload).status_code == 201
    assert action(client, path, "iniciar_cotacao", 1).status_code == 200
    assert send_quote(client, path, 2, quote_pdf(), fornecedores_cnpj=OTHER_CNPJ).status_code == 422
    mismatch = quote_pdf(issuer_cnpj="11.222.333/0001-81")
    response = send_quote(client, path, 2, mismatch)
    assert response.status_code == 422 and "difere" in response.json()["detail"]
    conflicting = quote_pdf(supplier="Fornecedor A<br/>CNPJ do emitente: 11.222.333/0001-81")
    assert "conflitantes" in send_quote(client, path, 2, conflicting).json()["detail"]
    a = quote_pdf(supplier="Fornecedor A")
    b = quote_pdf(supplier="Alias para Fornecedor A", issuer_cnpj="12.345.678/0001-95")
    assert add_supplier(client, OTHER_CNPJ, "Fornecedor B").status_code == 201
    duplicate = client.post(path + "/propostas", data={
        "versao": 2, "autor": "Operador", "fornecedores_cnpj": [CNPJ, OTHER_CNPJ],
    }, files=[("cotacoes", ("a.pdf", a)), ("cotacoes", ("b.pdf", a))])
    assert duplicate.status_code == 422 and "mesmo PDF" in duplicate.json()["detail"]
    proposal = client.post(path + "/propostas", data={
        "versao": 2, "autor": "Operador", "fornecedores_cnpj": [CNPJ, "12.345.678/0001-95"],
    }, files=[("cotacoes", ("a.pdf", a)), ("cotacoes", ("b.pdf", b))])
    assert proposal.status_code == 200, proposal.text
    result = proposal.json()["proposta"]
    assert [source["fornecedor_cnpj"] for source in result["fontes"]] == [CNPJ, CNPJ]
    assert result["relatorio"]["pedidos"] == []
    assert len(result["relatorio"]["pendencias"]) == 2
    assert all("mesma oferta" in pending["motivo"] for pending in result["relatorio"]["pendencias"])


def test_proposal_requires_issuer_identified_in_every_pdf(replenishment_app):
    client, _, _ = replenishment_app
    assert add_supplier(client).status_code == 201
    assert add_supplier(client, OTHER_CNPJ, "Fornecedor B").status_code == 201
    payload = solicitation()
    path = f"{BASE}/{payload['id']}"
    assert client.post(BASE, json=payload).status_code == 201
    assert action(client, path, "iniciar_cotacao", 1).status_code == 200
    client_cnpj = quote_pdf(supplier="Fornecedor A<br/>Cliente: Loja teste<br/>CNPJ: " + CNPJ, issuer_cnpj=None)
    no_cnpj = quote_pdf(supplier="Nome diferente no cabeçalho", issuer_cnpj=None)
    result = client.post(path + "/propostas", data={
        "versao": 2, "autor": "Operador", "fornecedores_cnpj": [CNPJ, OTHER_CNPJ],
    }, files=[("cotacoes", ("a.pdf", client_cnpj)), ("cotacoes", ("b.pdf", no_cnpj))])
    assert result.status_code == 422 and "identificar o CNPJ do emissor" in result.json()["detail"]
    assert client.get(path).json()["proposta"] is None
    assert send_quote(client, path, 2, no_cnpj, fornecedores_cnpj=OTHER_CNPJ).status_code == 422
    mixed_header = quote_pdf(
        supplier="Distribuidora A | Faturar para: Oficina B CNPJ: 11.222.333/0001-81", issuer_cnpj=None,
    )
    mixed = send_quote(client, path, 2, mixed_header, fornecedores_cnpj=OTHER_CNPJ)
    assert mixed.status_code == 422 and "identificar o CNPJ do emissor" in mixed.json()["detail"]
    for issuer_field in ("12.345.678/0001-95-00", f"{CNPJ} / {OTHER_CNPJ}", f"{CNPJ} CNPJ do emitente: {OTHER_CNPJ}"):
        malformed = send_quote(client, path, 2, quote_pdf(issuer_cnpj=issuer_field))
        assert malformed.status_code == 422 and "um único CNPJ válido" in malformed.json()["detail"]
    valid = send_quote(client, path, 2, quote_pdf(issuer_cnpj="12.345.678/0001-95"))
    assert valid.status_code == 200
    assert valid.json()["proposta"]["relatorio"]["versao_conferencia"] == 3


@pytest.mark.parametrize(("sku", "second_price", "legacy_subtotal"), [
    ("A-111", "R$ 39,90", "79.80"),
    ("FX-20", "R$ 41,90", "83.80"),
])
def test_pilot_holds_same_identity_with_different_stock_keys(replenishment_app, sku, second_price, legacy_subtotal):
    client, _, _ = replenishment_app
    assert add_supplier(client).status_code == 201
    payload = {**solicitation(), "lista": "2 Cabo de vela Uno Fire Bosch FX-20"}
    path = f"{BASE}/{payload['id']}"
    assert client.post(BASE, json=payload).status_code == 201
    assert action(client, path, "iniciar_cotacao", 1).status_code == 200
    with_sku = quote_pdf(sku=sku)
    without_sku = quote_pdf(sku="", price=second_price)
    files = [
        ("cotacoes", ("com-sku.pdf", with_sku, "application/pdf")),
        ("cotacoes", ("sem-sku.pdf", without_sku, "application/pdf")),
    ]
    proposed = client.post(path + "/propostas", data={
        "versao": 2, "autor": "Operador", "fornecedores_cnpj": [CNPJ, CNPJ],
    }, files=files)
    assert proposed.status_code == 200, proposed.text
    report = proposed.json()["proposta"]["relatorio"]
    assert not report["pedidos"]
    item, = report["pendencias"]
    assert "Confirme um saldo único" in item["motivo"]
    assert all(source in item["motivo"] for source in ("com-sku.pdf", "sem-sku.pdf", "SKU " + sku, "sem SKU"))
    original = client.post("/api/compra-rapida", data={
        "pedido": payload["lista"], "fornecedores": ["Fornecedor A", "Fornecedor A"],
    }, files=files)
    assert original.status_code == 200, original.text
    assert original.json()["pedidos"][0]["subtotal"] == legacy_subtotal
    assert not original.json()["pendencias"]


def test_duplicate_stock_uses_explicit_sku_for_shared_ean():
    def offer(
        index: int, sku: str | None, *, ean: str | None = "4006381333931", brand: str | None = None, supplier: str = CNPJ,
    ) -> Offer:
        raw = RawItem(descricao="Cabo de vela", codigo=sku, referencia="FX-20", page=1, row=2)
        doc = Quote(supplier, f"estoque-{index}.pdf", Extracted(termos=Terms(), itens=[raw], paginas=[], avisos=[]))
        return Offer(index, doc, ItemData(
            original=raw, descricao_normalizada="cabo de vela", ean_gtin=ean, referencia="FX-20", marca=brand,
        ))

    with_sku = offer(0, "FX-20")
    without_sku = offer(1, None)
    assert with_sku.stock_key == without_sku.stock_key
    blocked = duplicate_stock_blocks([with_sku, without_sku])
    assert set(blocked) == {0, 1}
    assert "EAN 4006381333931" in blocked[0] and "sem SKU" in blocked[0]
    assert duplicate_stock_blocks([with_sku, offer(1, "fx-20")]) == {}
    chained = duplicate_stock_blocks([
        offer(0, None),
        offer(1, "A-111", brand="bosch"),
        offer(2, "B-222", brand="bosch", ean="7891000315507"),
        offer(3, "C-333", brand="ngk", ean="7891000315507"),
        offer(4, "D-444", brand="ngk", ean=None),
        offer(5, "D-444", ean="5901234123457"),
        offer(6, "D-444", brand="ngk", supplier=OTHER_CNPJ),
    ])
    assert set(chained) == {0, 1, 2, 3, 4, 5}
    assert all("estoque-0.pdf" in reason and "estoque-5.pdf" in reason for reason in chained.values())


def test_replenishment_holds_stock_through_transitive_offer_identity(replenishment_app):
    def pdf(*, sku: str = "", ean: str = "", brand: str = "", reference: str = "") -> bytes:
        buffer = BytesIO()
        document = Canvas(buffer)
        document.drawString(35, 790, "Fornecedor: Fornecedor A")
        document.drawString(35, 770, "CNPJ do fornecedor: " + CNPJ)
        table = Table([
            ["Código", "Descrição", "Un.", "Qtd", "Preço unitário", "Marca", "Referência", "EAN"],
            [sku, "Cabo de vela Uno Fire", "UN", "4", "R$ 41,90", brand, reference, ean],
        ], colWidths=[54, 150, 32, 30, 66, 55, 62, 90])
        table.setStyle([("GRID", (0, 0), (-1, -1), 0.5, black)])
        table.wrapOn(document, 550, 80)
        table.drawOn(document, 30, 700)
        document.save()
        return buffer.getvalue()

    client, _, _ = replenishment_app
    assert add_supplier(client).status_code == 201
    payload = {**solicitation(), "lista": "2 Cabo de vela Uno Fire Bosch FX-20"}
    path = f"{BASE}/{payload['id']}"
    assert client.post(BASE, json=payload).status_code == 201
    assert action(client, path, "iniciar_cotacao", 1).status_code == 200
    files = [
        ("cotacoes", ("somente-ref.pdf", pdf(sku="A-111", brand="Bosch", reference="FX-20"), "application/pdf")),
        ("cotacoes", ("somente-ean.pdf", pdf(ean="4006381333931"), "application/pdf")),
        ("cotacoes", ("ean-e-ref.pdf", pdf(sku="A-111", ean="4006381333931", brand="Bosch", reference="FX-20"),
                      "application/pdf")),
    ]
    pilot = client.post(path + "/propostas", data={
        "versao": 2, "autor": "Operador", "fornecedores_cnpj": [CNPJ] * 3,
    }, files=files)
    assert pilot.status_code == 200, pilot.text
    report = pilot.json()["proposta"]["relatorio"]
    assert not report["pedidos"]
    pending, = report["pendencias"]
    assert "Confirme um saldo único" in pending["motivo"]
    for _, (filename, _, _) in files:
        assert filename in pending["motivo"]
    original = client.post("/api/compra-rapida", data={
        "pedido": payload["lista"], "fornecedores": ["Fornecedor A"] * 3,
    }, files=files)
    assert original.status_code == 200, original.text
    assert not original.json()["pendencias"]
    order, = original.json()["pedidos"]
    assert order["arquivo_pdf"] == "somente-ref.pdf"
    assert order["subtotal"] == "83.80"


def test_open_divergence_blocks_delivery_until_resolution(replenishment_app):
    client, _, _ = replenishment_app
    assert add_supplier(client).status_code == 201
    payload = solicitation()
    path = f"{BASE}/{payload['id']}"
    assert client.post(BASE, json=payload).status_code == 201
    assert action(client, path, "iniciar_cotacao", 1).status_code == 200
    proposal = send_quote(client, path, 2, quote_pdf()).json()["proposta"]
    assert action(client, path, "aprovar_proposta", 3, **approval(proposal)).status_code == 200
    assert action(client, path, "confirmar_pedidos", 4, nota="Pedido A-10 confirmado.").status_code == 200
    assert action(client, path, "resolver_divergencia", 5, nota="Sem divergência.").status_code == 409
    assert action(client, path, "registrar_divergencia", 5, nota="Peça em falta.").status_code == 422
    opened = action(client, path, "registrar_divergencia", 5, pedidos_afetados="Pedido A-10", nota="Peça em falta.")
    assert opened.status_code == 200, opened.text
    record = opened.json()["divergencia_aberta"]
    assert record == {"id": opened.json()["historico"][0]["id"], "nota": "Pedidos afetados: Pedido A-10\nPeça em falta."}
    assert client.get(path).json()["divergencia_aberta"] == record
    assert action(client, path, "registrar_divergencia", 6, pedidos_afetados="B-20", nota="Segunda divergência.").status_code == 409
    assert action(client, path, "registrar_entrega", 6, nota="Entrega completa.").status_code == 409
    resolved = action(client, path, "resolver_divergencia", 6, nota="Fornecedor repôs a peça, conferida na nota 991.")
    assert resolved.json()["divergencia_aberta"] is None
    assert resolved.json()["historico"][0]["nota"] == "Fornecedor repôs a peça, conferida na nota 991."
    assert resolved.json()["historico"][1]["id"] == record["id"]
    assert action(client, path, "registrar_entrega", 7, nota="Entrega completa.").json()["status"] == "entregue"


def test_migration_preserves_existing_proposal_and_requires_reapproval(replenishment_app):
    client, db, config = replenishment_app
    assert add_supplier(client).status_code == 201
    payload = solicitation()
    path = f"{BASE}/{payload['id']}"
    assert client.post(BASE, json=payload).status_code == 201
    assert action(client, path, "iniciar_cotacao", 1).status_code == 200
    pdf = quote_pdf()
    proposal = send_quote(client, path, 2, pdf).json()["proposta"]
    assert action(client, path, "aprovar_proposta", 3, **approval(proposal)).status_code == 200
    with db.transaction(write=True) as session:
        event = session.get(ReplenishmentEvent, proposal["id"])
        event.proposta = {**event.proposta, "versao_conferencia": 2}
    legacy = client.get(path).json()["proposta"]
    assert legacy["fontes"][0] == proposal["fontes"][0] and not legacy["conferencia_atual"]
    assert action(client, path, "confirmar_pedidos", 4, nota="Compra antiga.").status_code == 409
    with db.engine.begin() as connection:
        config.attributes["connection"] = connection
        command.downgrade(config, "0003")
        assert connection.scalar(text("SELECT COUNT(*) FROM replenishment_events")) == 4
        assert connection.scalar(text("SELECT conteudo FROM replenishment_sources")) == pdf
        command.upgrade(config, "head")
    history = client.get(path).json()
    assert history["status"] == "aprovada"
    assert history["historico"][0]["proposta_aprovada_id"] == proposal["id"]
    assert history["historico"][0]["aprovacao"] is None
    assert history["proposta"]["fontes"][0]["fornecedor_cnpj"] is None
    assert action(client, path, "confirmar_pedidos", 4, nota="Compra antiga.").status_code == 409
    assert action(client, path, "invalidar_aprovacao", 4, nota="Validar o fornecedor pelo cadastro.").status_code == 200


def test_replenishment_migration_downgrade_leaves_catalog(replenishment_app):
    _, db, config = replenishment_app
    with db.engine.begin() as connection:
        config.attributes["connection"] = connection
        command.downgrade(config, "0002")
        tables = inspect(connection).get_table_names()
        assert not any(table.startswith("replenishment") for table in tables)
        assert "products" in tables
    with db.transaction() as session:
        assert session.get(Supplier, "legado").nome == "Fornecedor antigo"
