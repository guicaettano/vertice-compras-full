"""Homologação local do MVP com banco migrado e arquivos sintéticos."""
from contextlib import nullcontext
from datetime import UTC, datetime, timedelta
from io import BytesIO
from zipfile import ZipFile

from openpyxl import Workbook, load_workbook
import pytest

from app.application import demand
from app.application.reviews import reviewed_examples_jsonl
from app.catalog.monthly_erp import SaleMovement
from app.catalog.stock_erp import ERPUnavailable
from app.main import create_app
from fastapi.testclient import TestClient
from tests.test_purchase_cycle import API, CYCLES, body, ok, post, upload
from tests.test_replenishment import (
    BASE, CNPJ as A, OTHER_CNPJ as B, action, add_supplier, approval, quote_pdf, replenishment_app,
)

PRODUCTS = [
    ["0001", "Cabo de vela Uno Fire", "UN", 25, "Bosch", "FX-20"],
    ["0003", "Pastilha de freio dianteira CG 160 CBS", "UN", 15, "TRW", "PF-44"],
]
QUOTE_HEADER = "cnpj;sku;descricao;unidade;embalagem;saldo;preco;frete;outros_custos;marca;referencia;validade\n"


def xlsx(rows):
    workbook = Workbook()
    for row in rows:
        workbook.active.append(row)
    buffer = BytesIO()
    workbook.save(buffer)
    workbook.close()
    return buffer.getvalue()


def default_list(client, key, *, store="rr-motos"):
    return ok(client.post(CYCLES + "/importar", headers={"Idempotency-Key": key},
                          data={"loja_id": store, "autor": "Teste"}, files={"arquivo": (
                              "necessidades.xlsx", xlsx([["sku", "descricao", "unidade", "quantidade", "marca",
                                                         "referencia"], *PRODUCTS]))}))


def round_for(client, state, suppliers):
    for supplier in suppliers:
        ok(add_supplier(client, supplier, f"Fornecedora {supplier[:2]}"))
    state = ok(post(client, state, "congelar"))
    return ok(post(client, state, "rodadas", fornecedores_cnpj=suppliers,
                   prazo=(datetime.now(UTC) + timedelta(days=2)).isoformat()))


def quote(supplier, prices, *, freight="0", a_description=None, a_reference=None, c_package="1"):
    lines = [QUOTE_HEADER]
    for product, price, quantity in zip(PRODUCTS, prices, (25, 15), strict=True):
        sku, description, unit, _, brand, code = product
        if sku == "0001":
            description = a_description if a_description is not None else description
            code = a_reference if a_reference is not None else code
        lines.append(f"{supplier};{sku};{description};{unit};{c_package if sku == '0003' else '1'};"
                     f"{quantity};{price};{freight};0;{brand};{code};2099-01-01\n")
    return "".join(lines).encode()


def test_demonstration_edit_restart_and_two_exports(replenishment_app):
    client, db, _ = replenishment_app
    payload = {"loja_id": "rr-motos", "autor": "Teste", "demonstracao": True}
    headers = {"Idempotency-Key": "demanda-sintetica"}
    state = ok(client.post(CYCLES + "/analisar", headers=headers, json=payload))
    assert {row["sku"]: row["quantidade"] for row in state["linhas"]} == {"A": 25, "B": 0, "C": 15}
    assert state["filtros"]["demonstracao"] and state["resumo"]["produtos_em_ruptura"] == 1
    revised = ok(post(client, state, "linhas/ajustar", motivo="Conferido", linhas=[
        {"sku": "A", "quantidade": 23}, {"sku": "C", "excluida": True},
    ]))
    assert post(client, state, "linhas/ajustar", motivo="Outra edição", linhas=[
        {"sku": "A", "quantidade": 22},
    ]).status_code == 409
    assert ok(client.post(CYCLES + "/analisar", headers=headers, json=payload)) == revised
    assert client.post(CYCLES + "/analisar", headers=headers, json={**payload, "cobertura_dias": 60}).status_code == 409
    with TestClient(create_app(client.app.state.settings), base_url="http://127.0.0.1",
                    client=("127.0.0.1", 12345)) as restarted:
        assert ok(restarted.get(f"{CYCLES}/{state['id']}")) == revised
    for destination in ("cotacao", "modelo", "interna"):
        response = client.get(f"{CYCLES}/{state['id']}/arquivos/{destination}")
        assert response.is_success, response.text
        workbook = load_workbook(BytesIO(response.content), read_only=True)
        rows = list(workbook.active.values)
        workbook.close()
        if destination == "interna":
            assert "custo_referencia" in rows[0]
            assert len(rows) == 4
        else:
            assert "custo_referencia" not in rows[0]
            assert [(row[0], row[5]) for row in rows[1:]] == [("A", 23)]


def test_scenario_345_manual_allocation_and_approved_workbooks(replenishment_app):
    client, _, _ = replenishment_app
    third = "04252011000110"
    state = round_for(client, default_list(client, "compra-sintetica"), [A, B, third])
    state = ok(upload(client, state, A, quote(A, ("10,00", "8,00"))))
    state = ok(upload(client, state, B, quote(B, ("9,00", "10,00"))))
    # A oferta barata com embalagem incompatível deve ficar fora da recomendação.
    state = ok(upload(client, state, third, quote(third, ("11,00", "1,00"), c_package="10")))
    assert {offer["cnpj"] for offer in state["ofertas"]} == {A, B, third}
    state = ok(post(client, state, "cenarios"))
    assert state["cenario"]["total"] == "345.00"
    assert {p["cnpj"]: p["total"] for p in state["cenario"]["pedidos"]} == {A: "120.00", B: "225.00"}
    manual = next(o for o in state["ofertas"] if o["cnpj"] == A and o["sku"] == "0001")
    state = ok(post(client, state, "selecionar", sku="0001", oferta_id=manual["id"], motivo="Preferência conferida"))
    assert state["cenario"]["total"] == "370.00"
    assert state["selecao_manual"]["0001"]["autor"] == "Teste"
    state = ok(post(client, state, "selecionar", sku="0001", oferta_id=None, motivo="Restaurar recomendação"))
    assert state["cenario"]["total"] == "345.00"
    state = ok(post(client, state, "propostas"))
    path = f"{BASE}/{state['reposicao_id']}"
    approved = ok(action(client, path, "aprovar_proposta", state["versao_reposicao"],
                         **approval({"id": state["proposta_id"]})))
    base = f"{API}/propostas/{state['proposta_id']}/arquivos/"
    with ZipFile(BytesIO(client.get(base + "todos").content)) as package:
        for supplier, total, sku in ((A, 120, "0003"), (B, 225, "0001")):
            content = package.read(f"pedido-{supplier}.xlsx")
            assert content == client.get(base + supplier).content
            workbook = load_workbook(BytesIO(content), read_only=True)
            rows = list(workbook.active.values)
            workbook.close()
            assert any(row[0] == "Total BRL" and row[1] == total for row in rows)
            assert any(row[0] == sku for row in rows)
    ok(action(client, path, "invalidar_aprovacao", approved["versao"], nota="Condições revisadas"))
    assert client.get(base + "todos").status_code == 409


def test_pdf_xlsx_csv_errors_and_critical_conflicts(replenishment_app):
    client, _, _ = replenishment_app
    third = "11444777000161"
    state = round_for(client, default_list(client, "importacao-independente"), [A, B, third])
    state = ok(upload(client, state, A, quote_pdf(), pdf=True))
    before = state
    assert upload(client, state, B, b"arquivo incorreto").status_code == 422
    assert ok(client.get(f"{CYCLES}/{state['id']}")) == before
    content = xlsx([
        ["codigo_interno", "descricao", "unidade", "quantidade_por_embalagem", "disponibilidade", "preco",
         "referencia", "marca"],
        ["0003", "Pastilha de freio traseira CG 160 CBS", "UN", 1, 15, "1.234,50", "PF-44", "TRW"],
    ])
    path = f"{API}/rodadas/{state['rodada_id']}/tabelas"
    state = ok(client.post(path, data=body(state, cnpj=B, condicoes='{"frete":"0","outros_custos":"0"}'),
                           files={"arquivo": ("precos.xlsx", content)}))
    blocked = next(o for o in state["ofertas"] if o["cnpj"] == B)
    assert blocked["preco"] == "1234.50"
    assert blocked["status"] == "bloqueada"
    result = client.post(f"{API}/decisoes/{blocked['id']}/resolver", json=body(
        state, acao="revisar", motivo="Tentativa de substituir posição", identidade="mesma_peca",
        comparavel_comercialmente=True,
    ))
    assert result.status_code == 409, result.text
    state = ok(upload(client, state, third, quote(third, ("10", "8"), c_package="")))
    plan = ok(post(client, state, "cenarios"))
    assert {f["canal"] for f in plan["fontes"]} == {"tabela", "pdf"}
    assert any(row["sku"] == "0003" for row in plan["cenario"]["faltas"])
    original = next(f for f in state["fontes"] if f["cnpj"] == B)
    assert client.get(f"{CYCLES}/{state['id']}/fontes/{original['id']}").content == content


def test_supervised_review_training_and_revocation(replenishment_app):
    client, db, _ = replenishment_app
    state = round_for(client, default_list(client, "rotulo-humano"), [A])
    state = ok(upload(client, state, A, quote(A, ("10", "8"), a_reference="")))
    decision = next(row for row in state["decisoes"] if row["sku"] == "0001")
    path = f"{API}/decisoes/{decision['id']}/resolver"
    state = ok(client.post(path, json=body(
        state, acao="revisar", identidade="mesma_peca", comparavel_comercialmente=True,
        motivo="Conferência do código do fabricante", publicar_vinculo=True,
    )))
    reviewed = next(row for row in state["ofertas"] if row["id"] == decision["id"])
    assert reviewed["status"] == "elegivel" and reviewed["revisao_humana"] == "mesma_peca"
    with db.transaction() as session:
        examples = list(reviewed_examples_jsonl(session, loja_id="rr-motos", autorizacao_confirmada=True))
        assert len(examples) == 1 and "validado_por_humano" in examples[0]
        assert "Conferência" not in examples[0] and A not in examples[0]
        assert list(reviewed_examples_jsonl(session, loja_id="rr-autopecas", autorizacao_confirmada=True)) == []
    separate = round_for(client, default_list(client, "loja-diferente", store="rr-autopecas"), [A])
    separate = ok(upload(client, separate, A, quote(A, ("10", "8"), a_reference="")))
    assert next(row for row in separate["ofertas"] if row["sku"] == "0001")["status"] != "elegivel"
    reused = round_for(client, default_list(client, "reutilizacao"), [A])
    reused = ok(upload(client, reused, A, quote(A, ("9", "8"), a_reference="")))
    assert next(row for row in reused["ofertas"] if row["sku"] == "0001")["vinculo_id"]
    state = ok(client.post(path, json=body(state, acao="revogar", motivo="Nova conferência necessária")))
    assert next(row for row in state["ofertas"] if row["id"] == decision["id"])["status"] == "revisao"
    with db.transaction() as session:
        assert list(reviewed_examples_jsonl(session, loja_id="rr-motos", autorizacao_confirmada=True)) == []


def test_erp_failure_preserves_previous_cycle_and_mocked_stock_reuses_net_sales(replenishment_app, monkeypatch):
    client, _, _ = replenishment_app
    def unavailable(_):
        raise ERPUnavailable("Estoque indisponível neste teste.")

    monkeypatch.setattr(demand, "source_client", unavailable)
    previous = default_list(client, "lista-anterior")
    request = {"loja_id": "rr-motos", "autor": "Teste", "modo": "erp"}
    headers = {"Idempotency-Key": "consulta-erp"}
    assert client.post(CYCLES + "/analisar", headers=headers, json=request).status_code == 503
    assert ok(client.get(f"{CYCLES}/{previous['id']}")) == previous
    monkeypatch.setattr(demand, "source_client", lambda _: nullcontext(object()))
    monkeypatch.setattr(demand, "resolve_store", lambda *_: "id-sintetico")
    monkeypatch.setattr(demand, "current_catalog", lambda *_: {
        "0001": {"external_id": "0001", "description": "Cabo de vela", "cci_unit": "UN", "stock": 5,
                 "cost_price": "10.00", "synced_at": datetime.now(UTC).isoformat()},
        "0002": {"external_id": "0002", "description": "Filtro de óleo", "cci_unit": "UN", "stock": 0,
                 "synced_at": datetime.now(UTC).isoformat()},
    })
    monkeypatch.setattr(demand, "cci_sales", lambda _c, _s, window: [
        SaleMovement("venda-sintetica", "0001", window.start + timedelta(days=1), "UN", 35, False, 5),
    ])
    calculated = ok(client.post(CYCLES + "/analisar", headers=headers, json=request))
    assert calculated["linhas"][0]["quantidade"] == 25
    assert calculated["linhas"][0]["vendas_periodo"] == 30
    assert calculated["linhas"][1]["situacao"] == "dados_insuficientes"
    assert calculated["linhas"][1]["quantidade"] == 0
    assert calculated["resumo"]["ultima_sincronizacao"]


def test_provisional_unknown_costs_and_reprocessing_preserve_original(replenishment_app):
    client, _, _ = replenishment_app
    state = round_for(client, default_list(client, "frete-desconhecido"), [A])
    content = quote(A, ("10", "8"), freight="")
    state = ok(upload(client, state, A, content))
    path = f"{CYCLES}/{state['id']}/fontes/{state['fontes'][0]['id']}"
    state = ok(post(client, state, "cenarios"))
    assert state["cenario"]["alternativas_pendentes"] or state["cenario"]["total"] is None
    assert post(client, state, "propostas").status_code == 409
    corrected = ok(client.post(path + "/reprocessar", json=body(
        state, motivo="Frete e desconto confirmados", condicoes={"frete": "0", "desconto": "5.00"},
    )))
    assert not corrected["cenario"]
    assert client.get(path).content == content
    state = ok(post(client, corrected, "cenarios"))
    assert state["cenario"]["total"] == "365.00"
    assert state["cenario"]["descontos"] == "5.00"


@pytest.mark.parametrize("requested,offered", [
    ("Coroa CG 160 42 dentes", "Coroa CG 160 43 dentes"),
    ("Retrovisor Honda CG lado esquerdo", "Retrovisor Honda CG lado direito"),
    ("Lâmpada farol H4 12V", "Lâmpada farol H4 24V"),
])
def test_technical_conflict_cannot_be_selected(replenishment_app, requested, offered):
    client, _, _ = replenishment_app
    state = ok(client.post(CYCLES, headers={"Idempotency-Key": "bloqueio-tecnico"}, json={
        "loja_id": "rr-motos", "autor": "Teste", "linhas": [
            {"sku": "0001", "descricao": requested, "unidade": "UN", "saldo": 0, "alvo": 1,
             "marca": "Bosch", "referencia": "FX-20"},
        ],
    }))
    state = round_for(client, state, [A])
    state = ok(upload(client, state, A, quote(A, ("10", "8"), a_description=offered)))
    incompatible = next(item for item in state["ofertas"] if item["sku"] == "0001")
    assert incompatible["status"] == "bloqueada", incompatible
    assert post(client, state, "selecionar", sku="0001", oferta_id=incompatible["id"],
                motivo="Conferência de incompatibilidade").status_code == 409
