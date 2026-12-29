"""Percurso assistido do guia em SQLite temporário, fora do gabarito de matching."""
from datetime import datetime, timedelta, timezone
from io import BytesIO

import pytest
from alembic import command
from openpyxl import load_workbook
from pdfplumber import open as open_pdf

from tests.test_replenishment import (
    BASE, CNPJ as A, OTHER_CNPJ as B, action, add_supplier, approval, quote_pdf, replenishment_app,
)

API = "/api/compras/v1"
CYCLES = API + "/ciclos"
LINES = [
    dict(sku="0001", saldo=2, alvo=10, descricao="Cabo de vela Uno Fire", unidade="UN", marca="Bosch", referencia="FX-20"),
    dict(sku="0002", saldo=1, alvo=6, descricao="Bucha da bandeja Uno", unidade="UN", marca="Axios", referencia="AX-10"),
    dict(sku="0003", saldo=0, alvo=3, descricao="Pastilha de freio dianteira", unidade="UN", marca="TRW", referencia="PF-44"),
]


def ok(response):
    assert response.is_success, response.text
    return response.json()


def create(client, **options):
    return client.post(CYCLES, headers={"Idempotency-Key": "pedido-1"}, json={
        "autor": "Teste", "loja_id": "rr-motos", "linhas": LINES, **options,
    })


def body(state, **args):
    return dict(autor="Teste", versao_esperada=state["versao"],
                versao_reposicao=state["versao_reposicao"], **args)


def post(client, state, step, **args):
    return client.post(CYCLES + "/" + state["id"] + "/" + step, json=body(state, **args))


def start(client, **options):
    ok(add_supplier(client, A, "=1+1"))
    ok(add_supplier(client, B, "Fornecedor B"))
    state = ok(create(client, **options))
    assert ok(create(client, **options)) == state
    path = CYCLES + "/" + state["id"]
    edit = path + "/linhas/0002"
    modified = ok(client.patch(edit, json=body(state, quantidade=4, motivo="teste interno")))
    assert client.patch(edit, json=body(state, quantidade=9, motivo="concorrência")).status_code == 409
    assert ok(client.get(path))["linhas"][1]["quantidade"] == 4
    restored = ok(client.patch(edit, json=body(modified, quantidade=5, motivo="saldo conferido")))
    frozen = ok(post(client, restored, "congelar"))
    assert client.patch(edit, json=body(frozen, quantidade=2, motivo="tarde")).status_code == 409
    return ok(post(client, frozen, "rodadas", fornecedores_cnpj=[A, B],
                   prazo=(datetime.now(timezone.utc) + timedelta(days=2)).isoformat()))


def table(supplier, corrected=False):
    header = "cnpj;sku;descricao;unidade;embalagem;saldo;preco;frete;outros_custos;marca;referencia;validade\n"
    return (header
            + f"{supplier};0001;Cabo de vela Uno Fire;UN;1;8;{10 if supplier == A else 11};0;0;Bosch;FX-20;2099-01-01\n"
            + f"{supplier};0002;Bucha da bandeja Uno;UN;1;{2 if supplier == A else 4};{8 if supplier == A else 9};0;0;Axios;AX-10;2099-01-01\n"
            + f"{supplier};0003;Pastilha de freio {'traseira' if supplier == A else 'dianteira'};UN;"
            + f"{1 if supplier == A or corrected else ''};3;7;0;0;TRW;PF-44;2099-01-01\n").encode()


def upload(client, state, supplier, content=None, pdf=False, **options):
    path = API + "/rodadas/" + state["rodada_id"] + ("/pdfs" if pdf else "/tabelas")
    return client.post(path, data=body(state, cnpj=supplier, **options),
                       files={"arquivo": ("cotacao.pdf" if pdf else "cotacao.csv", content or table(supplier))})


def prepare(client, **options):
    state = start(client, **options)
    first = ok(upload(client, state, A))
    assert ok(upload(client, state, A)) == first
    second = ok(upload(client, first, B))
    assert ok(upload(client, second, A)) == second
    assert len(second["ofertas"]) == 6
    result = ok(post(client, second, "cenarios"))
    assert result["cenario"]["total"] == "123.00", result["ofertas"]
    assert sorted(order["subtotal"] for order in result["cenario"]["pedidos"]) == ["27.00", "96.00"]
    shortage, = result["cenario"]["faltas"]
    assert (shortage["sku"], shortage["quantidade"]) == ("0003", 3)
    return result


def test_order_pdf_contains_the_committed_selection_and_repeats_the_header(replenishment_app):
    client, _, _ = replenishment_app
    lines = [
        dict(sku=f"P{index:03}", saldo=0, alvo=2, descricao=f"Peça para direção & suspensão {index:03}",
             unidade="UN", marca="Oficina", referencia=f"REF-{index:03}")
        for index in range(1, 71)
    ]
    state = ok(create(client, linhas=lines))
    state = ok(post(client, state, "linhas/ajustar", motivo="Separação após revisão", linhas=[
        {"sku": "P001", "quantidade": 17},
        {"sku": "P002", "excluida": True},
    ]))
    path = CYCLES + "/" + state["id"]
    response = client.get(path + "/arquivos/pedido")
    assert response.is_success, response.text
    assert response.headers["content-type"] == "application/pdf"
    assert response.headers["content-disposition"].startswith("attachment;")
    assert response.headers["content-disposition"].endswith(f"-{state['versao']}.pdf")
    assert "no-store" in response.headers["cache-control"]
    with open_pdf(BytesIO(response.content)) as pdf:
        assert len(pdf.pages) > 1
        pages = [page.extract_text() for page in pdf.pages]
    assert all("Código Produto Qtd. Unidade" in page for page in pages)
    content = "\n".join(pages)
    assert "P001 Peça para direção & suspensão 001 17 UN" in content
    assert "Oficina · Ref. REF-001" in content
    assert "P002" not in content
    assert "P070 Peça para direção & suspensão 070 2 UN" in content
    assert ok(client.get(path)) == state


def test_order_pdf_requires_selected_items(replenishment_app):
    client, _, _ = replenishment_app
    state = ok(create(client, linhas=[dict(LINES[0], quantidade=0)]))
    response = client.get(f"{CYCLES}/{state['id']}/arquivos/pedido")
    assert response.status_code == 409
    assert "Não há itens selecionados" in response.json()["detail"]


def test_three_skus_to_orders(replenishment_app):
    client, db, config = replenishment_app
    state = prepare(client)
    proposed = ok(post(client, state, "propostas"))
    assert ok(post(client, proposed, "propostas")) == proposed
    proposal = proposed["proposta_id"]
    path = BASE + "/" + state["reposicao_id"]
    download = API + "/propostas/" + proposal + "/arquivos/"
    assert client.get(download + A).status_code == 409
    data = approval({"id": proposal})
    version = proposed["versao_reposicao"]
    assert action(client, path, "aprovar_proposta", version,
                  **{**data, "ciente_das_pendencias": False}).status_code == 422
    approved = ok(action(client, path, "aprovar_proposta", version, **data))
    assert ok(action(client, path, "aprovar_proposta", version, **data)) == approved
    for destination in [A, B, "interno", "faltas"]:
        content = client.get(download + destination).content
        assert content == client.get(download + destination).content
        sheet = load_workbook(BytesIO(content)).active
        assert all(cell.data_type != "f" for row in sheet for cell in row)
        if destination == A:
            values = [cell.value for row in sheet for cell in row]
            assert "0001" in values and 96 in values and B not in values and "teste interno" not in values
    ok(action(client, path, "invalidar_aprovacao", approved["versao"], nota="Condição alterada"))
    assert client.get(download + A).status_code == 409
    with pytest.raises(RuntimeError, match="Downgrade 0006 bloqueado"), db.engine.begin() as connection:
        config.attributes["connection"] = connection
        command.downgrade(config, "0005")


def test_corrected_response_invalidates_proposal(replenishment_app):
    client, _, _ = replenishment_app
    proposed = ok(post(client, prepare(client), "propostas"))
    corrected = ok(upload(client, proposed, B, table(B, corrected=True), motivo="Embalagem confirmada"))
    assert not corrected["proposta_id"] and not corrected["cenario"]
    revised = ok(post(client, corrected, "cenarios"))
    assert revised["cenario"]["total"] == "144.00"
    renewed = ok(post(client, revised, "propostas"))
    assert action(client, BASE + "/" + renewed["reposicao_id"], "aprovar_proposta",
                  renewed["versao_reposicao"], **approval({"id": proposed["proposta_id"]})).status_code == 409


def test_budget_and_conflicts(replenishment_app):
    client, _, _ = replenishment_app
    state = prepare(client, orcamento="120.00")
    assert state["cenario"]["bloqueios"]
    assert post(client, state, "propostas").status_code == 409
    assert create(client).status_code == 409
    assert upload(client, state, B, table(A)).status_code == 422


def test_pdf_requires_issuer_and_correction(replenishment_app):
    client, _, _ = replenishment_app
    state = start(client)
    assert upload(client, state, B, quote_pdf(), pdf=True).status_code == 422
    first = ok(upload(client, state, A, quote_pdf(), pdf=True))
    assert first["ofertas"][0]["status"] != "elegivel"
    assert upload(client, first, A).status_code == 409
    corrected = ok(upload(client, first, A, motivo="Tabela confirmada"))
    assert len(corrected["fontes"]) == 1 and len(corrected["ofertas"]) == 3
    decision = corrected["decisoes"][0]
    path = API + "/decisoes/" + decision["id"] + "/resolver"
    rejected = ok(client.post(path, json=body(corrected, acao="recusar", motivo="posição")))
    assert rejected["decisoes"][0]["estado"] == "recusada"
    revoked = ok(client.post(path, json=body(rejected, acao="revogar", motivo="nova análise")))
    assert revoked["decisoes"][0]["estado"] == "aberta"


def test_revision_archives_round_sources_and_proposal(replenishment_app):
    client, _, _ = replenishment_app
    proposed = ok(post(client, prepare(client), "propostas"))
    revised = ok(post(client, proposed, "revisar", motivo="Corrigir demanda"))
    assert not revised["proposta_id"] and not revised["rodada_id"] and not revised["reposicao_id"]
    path = CYCLES + "/" + revised["id"]
    original = proposed["fontes"][0]
    assert client.get(path + "/fontes/" + original["id"]).content == table(original["cnpj"])
    assert upload(client, proposed, A).status_code == 404
    request = BASE + "/" + proposed["reposicao_id"]
    version = ok(client.get(request))["versao"]
    assert action(client, request, "aprovar_proposta", version,
                  **approval({"id": proposed["proposta_id"]})).status_code == 409
    frozen = ok(post(client, revised, "congelar"))
    assert frozen["reposicao_id"] != proposed["reposicao_id"]
    assert not frozen["fontes"] and not frozen["ofertas"]


def test_price_history_stays_with_store_and_terms(replenishment_app):
    client, _, _ = replenishment_app
    first = ok(upload(client, start(client), A))
    price = table(A).replace(b";10;0;0;", b";12;0;0;")
    changed = ok(upload(client, first, A, price, motivo="Preço atualizado"))
    prior, = changed["ofertas"][0]["historico_precos"]
    assert prior["preco"] == "10.00" and prior["origem"] == "cotado"
    assert prior["fonte_id"] == first["fontes"][0]["id"]
    revised = ok(upload(client, changed, A, price.replace(b";12;0;0;", b";12;5;0;"), motivo="Frete"))
    assert not revised["ofertas"][0]["historico_precos"]
