"""Exercita o agente com PDFs e banco descartável nas rotas do piloto."""
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from io import BytesIO, StringIO
from pathlib import Path
from threading import Event

import pytest
from alembic import command
from fastapi.testclient import TestClient
from reportlab.lib.colors import black
from reportlab.pdfgen.canvas import Canvas
from reportlab.platypus import Table
from sqlalchemy import inspect, text
from sqlalchemy import event as sa_event

from app import quotation_rounds as rounds
from app.api import quotation_round_routes as round_api
from app.config import Settings
from app.main import create_app
from app.models.entities import QuotationRound, ReplenishmentEvent
from examples.seed import quotation_pdf
from tests.test_replenishment import (
    BASE, CNPJ, LOCAL, OTHER_CNPJ, action, add_supplier, approval, quote_pdf, replenishment_app,
    send_quote, solicitation,
)


def prepare(client: TestClient) -> str:
    assert add_supplier(client).status_code == 201
    assert add_supplier(client, OTHER_CNPJ, "Fornecedor B").status_code == 201
    data = {**solicitation(), "nota": "Nota interna da loja"}
    assert client.post(BASE, json=data).status_code == 201
    return f"{BASE}/{data['id']}"


def open_round(client: TestClient, path: str, version: int = 1, suppliers: list[str] | None = None):
    return client.post(path + "/rodadas", json={
        "versao": version, "autor": "Operador", "fornecedores_cnpj": suppliers or [CNPJ, OTHER_CNPJ],
        "prazo": (datetime.now(timezone(timedelta(hours=-3))) + timedelta(minutes=45)).isoformat(),
        "condicoes": "Frete para Salvador e pagamento em 30 dias.",
    })


def event(client, path, cnpj, version, kind, **fields):
    return client.post(f"{path}/fornecedores/{cnpj}/eventos", json={
        "versao": version, "autor": "Operador", "tipo": kind, **fields,
    })


def pdf_response(client, path, cnpj, version, *files, mode="responder", reason=None, headers=None):
    data = {"versao": str(version), "autor": "Operador", "modo": mode}
    if reason is not None:
        data["motivo"] = reason
    return client.post(f"{path}/fornecedores/{cnpj}/pdfs", data=data, headers=headers,
                       files=[("cotacoes", (filename, contents, "application/pdf")) for filename, contents in files])


def test_agent_drafts_collects_and_prepares_proposal(replenishment_app, monkeypatch):
    client, db, _ = replenishment_app
    path = prepare(client)
    started = open_round(client, path)
    assert started.status_code == 201, started.text
    state = started.json()
    assert (state["status"], state["versao"]) == ("em_cotacao", 3)
    assert state["historico"][0]["origem"] == "agente"
    assert state["historico"][1]["origem"] == "operacao"
    first_round, = state["rodadas"]
    round_path = f"{path}/rodadas/{first_round['id']}"
    first, second = first_round["fornecedores"]
    assert first["enviada_em"] is None and first["resposta"] == "aguardando"
    assert first["proximo_passo"] == "copiar_solicitacao"
    assert first["rascunho_cobranca"] is None and first["prazo_passou"] is False
    draft = first["rascunho_solicitacao"]
    assert "CNPJ do fornecedor:" in draft
    assert CNPJ not in draft
    assert state["lista"] in draft
    assert "até" in draft and "até" not in first["rascunho_solicitacao_tardia"]
    assert state["lista"] in first["rascunho_solicitacao_tardia"]
    assert "Frete para Salvador e pagamento em 30 dias." in draft
    assert "Nota interna da loja" not in draft
    assert first["nome"] in draft and second["nome"] in second["rascunho_solicitacao"]
    assert open_round(client, path, state["versao"]).status_code == 409
    assert send_quote(client, path, state["versao"], quote_pdf()).status_code == 409

    sent = event(client, round_path, CNPJ, state["versao"], "registrar_envio").json()
    assert sent["historico"][0]["origem"] == "operacao"
    assert sent["rodadas"][0]["fornecedores"][0]["proximo_passo"] == "aguardar_resposta"
    assert event(client, round_path, CNPJ, sent["versao"], "registrar_envio").status_code == 409
    when = datetime.fromisoformat(first_round["prazo"]) + timedelta(minutes=1)
    monkeypatch.setattr(rounds, "now", lambda: when)
    overdue = client.get(path).json()["rodadas"][0]["fornecedores"]
    assert overdue[0]["proximo_passo"] == "copiar_cobranca"
    assert "O prazo solicitado" in overdue[0]["rascunho_cobranca"]
    assert overdue[1]["prazo_passou"] and overdue[1]["rascunho_cobranca"] is None
    assert "quando consegue responder" in overdue[1]["rascunho_solicitacao"]
    assert "até" not in overdue[1]["rascunho_solicitacao"]

    invalid = pdf_response(client, round_path, CNPJ, sent["versao"], ("errado.pdf", quote_pdf(issuer_cnpj=OTHER_CNPJ)))
    assert invalid.status_code == 422 and "difere" in invalid.json()["detail"]
    assert client.get(path).json()["versao"] == sent["versao"]
    first_pdf = quote_pdf()
    second_pdf = quotation_pdf(
        f"Fornecedor A<br/>CNPJ do fornecedor: {CNPJ}",
        [["AX-11", "Bucha da bandeja Uno", "UN", "6", "R$ 14,00", "Axios", "AX-10"]],
    )
    received = pdf_response(client, round_path, CNPJ, sent["versao"], ("cabos.pdf", first_pdf), ("buchas.pdf", second_pdf))
    assert received.status_code == 200, received.text
    waiting = received.json()
    assert waiting["proposta"] is None
    seller = waiting["rodadas"][0]["fornecedores"][0]
    assert seller["resposta"] == "com_pdf" and len(seller["fontes"]) == 2
    cable = next(source for source in seller["fontes"] if source["arquivo_pdf"] == "cabos.pdf")
    assert cable["cnpj_evidencia"]["pagina"] == 1
    assert client.get(f"{round_path}/fontes/{cable['id']}").content == first_pdf
    assert event(client, round_path, OTHER_CNPJ, waiting["versao"] - 1, "sem_oferta", nota="Sem estoque.").status_code == 409
    answer = event(client, round_path, OTHER_CNPJ, waiting["versao"], "sem_oferta", nota="Sem estoque.")
    assert answer.status_code == 200, answer.text
    result = answer.json()
    assert result["status"] == "proposta_pronta"
    assert result["rodadas"][0]["resultado"] == "proposta_gerada"
    assert result["rodadas"][0]["fornecedores"][1]["nota"] == "Sem estoque."
    assert result["historico"][0]["tipo"] == "salvar_proposta" and result["historico"][0]["origem"] == "agente"
    assert result["historico"][1]["origem"] == "operacao"
    proposal = result["proposta"]
    assert proposal["relatorio"]["rodada_id"] == first_round["id"]
    assert proposal["relatorio"]["totais_pecas"] == {"BRL": "97.80"}
    assert client.get(f"{path}/propostas/{proposal['id']}/fontes/{cable['id']}").content == first_pdf
    approved = action(client, path, "aprovar_proposta", result["versao"], **approval(proposal))
    assert approved.status_code == 200, approved.text
    assert action(client, path, "confirmar_pedidos", approved.json()["versao"], nota="Pedido confirmado.").status_code == 200

    with TestClient(create_app(Settings(data_dir=Path(db.engine.url.database).parent)), **LOCAL) as restarted:
        persisted = restarted.get(path).json()
        assert persisted["status"] == "confirmada" and persisted["proposta"] == proposal
        assert restarted.get(f"{round_path}/fontes/{cable['id']}").content == first_pdf


def test_agent_early_close_keeps_waiting_supplier_and_can_restart(replenishment_app):
    client, _, _ = replenishment_app
    path = prepare(client)
    started = open_round(client, path).json()
    round_path = f"{path}/rodadas/{started['rodadas'][0]['id']}"
    no_offer = event(client, round_path, CNPJ, started["versao"], "sem_oferta", nota="Lista fora do catálogo.").json()
    assert not no_offer["rodadas"][0]["encerrada_em"]
    assert client.post(round_path + "/encerrar", json={"versao": no_offer["versao"], "autor": "Operador"}).status_code == 422
    ended = client.post(round_path + "/encerrar", json={
        "versao": no_offer["versao"], "autor": "Operador", "motivo": "Compra da loja precisa sair hoje.",
    }).json()
    first = ended["rodadas"][0]
    assert first["resultado"] == "sem_ofertas" and ended["proposta"] is None
    assert first["fornecedores"][0]["resposta"] == "sem_oferta"
    assert first["fornecedores"][1]["resposta"] == "aguardando"
    assert first["fornecedores"][1]["proximo_passo"] is None
    assert first["motivo_encerramento"] == "Compra da loja precisa sair hoje."
    assert ended["historico"][0]["origem"] == "agente" and ended["historico"][1]["origem"] == "operacao"
    assert event(client, round_path, OTHER_CNPJ, ended["versao"], "sem_oferta", nota="Tarde.").status_code == 409
    assert send_quote(client, path, ended["versao"], quote_pdf()).status_code == 409
    again = open_round(client, path, ended["versao"], [OTHER_CNPJ])
    assert again.status_code == 201, again.text
    rounds_seen = again.json()["rodadas"]
    assert len(rounds_seen) == 2 and rounds_seen[1] == first
    second_path = f"{path}/rodadas/{rounds_seen[0]['id']}"
    completed = event(client, second_path, OTHER_CNPJ, again.json()["versao"], "sem_oferta", nota="Sem estoque.").json()
    assert completed["rodadas"][0]["resultado"] == "sem_ofertas"
    assert completed["rodadas"][0]["motivo_encerramento"] is None


@pytest.mark.parametrize(("reference", "result"), [("FX-20", "proposta_gerada"), ("FX-99", "sem_ofertas_elegiveis")])
def test_agent_early_close_uses_only_received_quotes(replenishment_app, reference, result):
    client, _, _ = replenishment_app
    path = prepare(client)
    started = open_round(client, path).json()
    round_path = f"{path}/rodadas/{started['rodadas'][0]['id']}"
    received = pdf_response(client, round_path, CNPJ, started["versao"], ("cotacao.pdf", quote_pdf(reference=reference)))
    assert received.status_code == 200, received.text
    assert received.json()["proposta"] is None
    closed = client.post(round_path + "/encerrar", json={
        "versao": received.json()["versao"], "autor": "Operador", "motivo": "Prazo da loja terminou.",
    })
    assert closed.status_code == 200, closed.text
    state = closed.json()
    assert state["rodadas"][0]["fornecedores"][1]["resposta"] == "aguardando"
    assert state["rodadas"][0]["resultado"] == result
    assert state["proposta"]["fontes"][0]["arquivo_pdf"] == "cotacao.pdf"
    assert state["proposta"]["relatorio"]["fornecedores_sem_retorno"] == [
        {"fornecedor": "Fornecedor B", "fornecedor_cnpj": OTHER_CNPJ},
    ]
    if result == "sem_ofertas_elegiveis":
        assert not state["proposta"]["relatorio"]["pedidos"]
        assert open_round(client, path, state["versao"]).status_code == 409
        reopened = action(client, path, "reabrir_cotacao", state["versao"], nota="Pedir nova cotação.")
        assert open_round(client, path, reopened.json()["versao"]).status_code == 201


def test_agent_rolls_back_failed_last_response_and_retries(replenishment_app, monkeypatch):
    client, _, _ = replenishment_app
    path = prepare(client)
    started = open_round(client, path, suppliers=[CNPJ]).json()
    round_path = f"{path}/rodadas/{started['rodadas'][0]['id']}"
    assert pdf_response(client, round_path, CNPJ, started["versao"], ("invalido.pdf", b"not pdf")).status_code == 422

    def fail(*args, **kwargs):
        raise RuntimeError("Motor temporariamente indisponível.")

    with monkeypatch.context() as patched:
        patched.setattr(rounds.operation, "prepare_report", fail)
        fault = pdf_response(client, round_path, CNPJ, started["versao"], ("cotacao.pdf", quote_pdf()))
    assert fault.status_code == 422 and "última ação não foi registrada" in fault.json()["detail"]
    stalled = client.get(path).json()
    assert stalled["versao"] == started["versao"]
    assert stalled["rodadas"][0]["fornecedores"][0]["fontes"] == []
    assert stalled["rodadas"][0]["fornecedores"][0]["resposta"] == "aguardando"
    resumed = pdf_response(client, round_path, CNPJ, stalled["versao"], ("cotacao.pdf", quote_pdf()))
    assert resumed.status_code == 200, resumed.text
    assert resumed.json()["proposta"] is not None


def test_round_writes_are_versioned_concurrently(replenishment_app):
    client, _, _ = replenishment_app
    path = prepare(client)
    started = open_round(client, path).json()
    round_path = f"{path}/rodadas/{started['rodadas'][0]['id']}"

    def send(cnpj):
        return event(client, round_path, cnpj, started["versao"], "registrar_envio").status_code

    with ThreadPoolExecutor(max_workers=2) as executor:
        assert sorted(executor.map(send, [CNPJ, OTHER_CNPJ])) == [200, 409]
    state = client.get(path).json()
    outstanding, = [seller for seller in state["rodadas"][0]["fornecedores"] if seller["enviada_em"] is None]
    assert event(client, round_path, outstanding["cnpj"], state["versao"], "registrar_envio").status_code == 200
    assert all(seller["enviada_em"] for seller in client.get(path).json()["rodadas"][0]["fornecedores"])


def test_round_reads_version_and_supplier_state_together(replenishment_app, monkeypatch):
    client, _, _ = replenishment_app
    path = prepare(client)
    started = open_round(client, path).json()
    round_path = f"{path}/rodadas/{started['rodadas'][0]['id']}"
    reader_waiting, resume_read, writer_started = Event(), Event(), Event()
    original = rounds.round_history

    def pause_first_read(*args):
        if not reader_waiting.is_set():
            reader_waiting.set()
            assert resume_read.wait(8)
        return original(*args)

    def write():
        writer_started.set()
        return event(client, round_path, CNPJ, started["versao"], "registrar_envio")

    monkeypatch.setattr(rounds, "round_history", pause_first_read)
    with ThreadPoolExecutor(max_workers=2) as executor:
        reader = executor.submit(client.get, path)
        assert reader_waiting.wait(8)
        writer = executor.submit(write)
        assert writer_started.wait(8)
        try:
            with pytest.raises(TimeoutError):
                writer.result(timeout=0.2)
        finally:
            resume_read.set()
        snapshot = reader.result(timeout=8).json()
        assert writer.result(timeout=8).status_code == 200
    assert snapshot["versao"] == started["versao"]
    assert snapshot["rodadas"][0]["fornecedores"][0]["enviada_em"] is None
    assert client.get(path).json()["rodadas"][0]["fornecedores"][0]["enviada_em"]


def test_quotations_require_matching_issuer_on_every_offer_page(replenishment_app):
    def pdf(*pages):
        buffer = BytesIO()
        canvas = Canvas(buffer)
        for headers, item in pages:
            for index, header in enumerate(headers):
                canvas.drawString(45, 795 - 16 * index, header)
            if item:
                table = Table([["Código", "Descrição", "Un.", "Qtd", "Preço unitário", "Marca", "Referência"], item],
                              colWidths=[52, 181, 38, 35, 68, 62, 74])
                table.setStyle([("GRID", (0, 0), (-1, -1), 0.5, black)])
                table.wrapOn(canvas, 550, 80)
                table.drawOn(canvas, 40, 670)
            canvas.showPage()
        canvas.save()
        return buffer.getvalue()

    client, db, _ = replenishment_app
    path = prepare(client)
    started = open_round(client, path, suppliers=[CNPJ]).json()
    round_path = f"{path}/rodadas/{started['rodadas'][0]['id']}"
    issuer = f"CNPJ do fornecedor: {CNPJ}"
    cabo = ["A-111", "Cabo de vela Uno Fire", "UN", "4", "R$ 41,90", "Bosch", "FX-20"]
    bucha = ["AX-11", "Bucha da bandeja Uno", "UN", "6", "R$ 14,00", "Axios", "AX-10"]
    missing = pdf(([issuer], None), (["Cotação consolidada"], cabo))
    branch = pdf(([issuer], None), ([issuer, f"CNPJ da filial: {OTHER_CNPJ}"], cabo))
    billing_branch = pdf(([issuer], cabo), ([issuer, f"CNPJ da filial faturadora: {OTHER_CNPJ}"], bucha))
    mixed_buyer = pdf(([issuer], cabo), ([issuer, f"Cliente: Loja | Filial faturadora CNPJ: {OTHER_CNPJ}"], bucha))
    bare_buyer = pdf(([issuer], cabo), ([issuer, f"Cliente: Loja | CNPJ: {OTHER_CNPJ}"], bucha))
    mixed_buyer_field = pdf(([issuer], cabo), ([issuer, f"CNPJ do cliente: {OTHER_CNPJ} | Filial {CNPJ}"], bucha))
    buyer_with_branch = pdf(([issuer], cabo), (
        [issuer, f"CNPJ do cliente: {OTHER_CNPJ} | IE: ISENTO | CNPJ da filial: {OTHER_CNPJ}"], bucha,
    ))
    malformed_buyer = pdf(([issuer], cabo), ([issuer, f"CNPJ do cliente: {OTHER_CNPJ}-00 | IE: ISENTO"], bucha))
    hidden_branch = [
        pdf(([issuer], cabo), ([issuer, f"CNPJ do cliente: {OTHER_CNPJ} | IE: {number}"], bucha))
        for number in ("11.222.333/0002-62", "11222333000262", "11.222.333.0002-62")
    ]
    for invalid, error in (
        (missing, "na página 2 com ofertas"),
        (branch, "CNPJ de filial, matriz ou emissor conflitante"),
        (billing_branch, "CNPJ de filial, matriz ou emissor conflitante na página 2"),
        (mixed_buyer, "CNPJ de filial, matriz ou emissor conflitante na página 2"),
        (bare_buyer, "CNPJ de filial, matriz ou emissor conflitante na página 2"),
        (mixed_buyer_field, "Separe o CNPJ do comprador"),
        (buyer_with_branch, "CNPJ de filial, matriz ou emissor conflitante na página 2"),
        (malformed_buyer, "Separe o CNPJ do comprador"),
        *((document, "Separe o CNPJ do comprador") for document in hidden_branch),
    ):
        response = pdf_response(client, round_path, CNPJ, started["versao"], ("consolidado.pdf", invalid))
        assert response.status_code == 422 and error in response.json()["detail"]
    assert client.get(path).json()["versao"] == started["versao"]
    eligible = pdf(([issuer, f"CNPJ do cliente: {OTHER_CNPJ} | IE: ISENTO"], cabo),
                   ([issuer, f"CNPJ do comprador: {OTHER_CNPJ} | Inscrição Estadual: 110.042.490.114"], bucha))
    uploaded = pdf_response(client, round_path, CNPJ, started["versao"], ("cotacao.pdf", eligible))
    assert uploaded.status_code == 200, uploaded.text
    proposal = uploaded.json()["proposta"]
    assert proposal["fontes"][0]["cnpj_evidencia"]["paginas"] == [1, 2]
    assert proposal["fontes"][0]["cnpj_evidencia"]["versao_emissor"] == 4
    assert proposal["relatorio"]["totais_pecas"] == {"BRL": "97.80"}
    approved = action(client, path, "aprovar_proposta", uploaded.json()["versao"], **approval(proposal))
    assert approved.status_code == 200
    with db.transaction(write=True) as session:
        event = session.get(ReplenishmentEvent, proposal["id"])
        event.proposta = {**event.proposta, "cnpj_origem": {
            source_id: {**evidence, "versao_emissor": 3} for source_id, evidence in event.proposta["cnpj_origem"].items()
        }}
    old = client.get(path).json()["proposta"]
    assert not old["conferencia_atual"] and old["fontes"][0]["cnpj_evidencia"]["versao_emissor"] == 3
    assert action(client, path, "confirmar_pedidos", approved.json()["versao"], nota="Pedido confirmado.").status_code == 409
    legacy = client.post("/api/compra-rapida", data={
        "pedido": "2 Cabo de vela Uno Fire Bosch FX-20", "fornecedores": ["Fornecedor A"],
    }, files={"cotacoes": ("consolidado.pdf", missing, "application/pdf")})
    assert legacy.status_code == 200 and legacy.json()["pedidos"][0]["subtotal"] == "83.80"


def test_historical_proposal_derives_missing_supplier_list_without_writing_snapshot(replenishment_app):
    client, db, _ = replenishment_app
    path = prepare(client)
    opened = open_round(client, path).json()
    round_path = f"{path}/rodadas/{opened['rodadas'][0]['id']}"
    response = pdf_response(client, round_path, CNPJ, opened["versao"], ("cotacao.pdf", quote_pdf())).json()
    closed = client.post(round_path + "/encerrar", json={
        "versao": response["versao"], "autor": "Operador", "motivo": "Prazo da loja terminou.",
    }).json()
    proposal_id = closed["proposta"]["id"]
    with db.transaction(write=True) as session:
        proposal = session.get(ReplenishmentEvent, proposal_id)
        proposal.proposta = {key: value for key, value in proposal.proposta.items() if key != "fornecedores_sem_retorno"}

    expected = [{"fornecedor": "Fornecedor B", "fornecedor_cnpj": OTHER_CNPJ}]
    assert client.get(path).json()["proposta"]["relatorio"]["fornecedores_sem_retorno"] == expected
    reopened = action(client, path, "reabrir_cotacao", closed["versao"], nota="Novas cotações.")
    assert reopened.status_code == 200 and reopened.json()["proposta"] is None
    assert client.get(f"{path}/propostas/{proposal_id}").json()["relatorio"]["fornecedores_sem_retorno"] == expected
    with db.transaction() as session:
        assert "fornecedores_sem_retorno" not in session.get(ReplenishmentEvent, proposal_id).proposta

    legacy_data = solicitation()
    legacy_path = f"{BASE}/{legacy_data['id']}"
    assert client.post(BASE, json=legacy_data).status_code == 201
    assert action(client, legacy_path, "iniciar_cotacao", 1).status_code == 200
    legacy_proposal = send_quote(client, legacy_path, 2, quote_pdf()).json()["proposta"]
    assert "fornecedores_sem_retorno" not in legacy_proposal["relatorio"]


def test_active_round_corrects_and_complements_responses_without_losing_pdfs(replenishment_app, monkeypatch):
    client, _, _ = replenishment_app
    path = prepare(client)
    started = open_round(client, path).json()
    round_path = f"{path}/rodadas/{started['rodadas'][0]['id']}"
    original = quote_pdf()
    first = pdf_response(client, round_path, CNPJ, started["versao"], ("original.pdf", original)).json()
    assert pdf_response(client, round_path, CNPJ, first["versao"], ("novo.pdf", quote_pdf()), mode="complementar"
                        ).status_code == 422
    assert pdf_response(client, round_path, CNPJ, first["versao"], ("igual.pdf", original), mode="complementar",
                        reason="Teste de duplicação.").status_code == 422
    supplement = quotation_pdf(f"Fornecedor A<br/>CNPJ do fornecedor: {CNPJ}", [
        ["AX-11", "Bucha da bandeja Uno", "UN", "6", "R$ 14,00", "Axios", "AX-10"],
    ])
    two = pdf_response(client, round_path, CNPJ, first["versao"], ("complemento.pdf", supplement), mode="complementar",
                       reason="Fornecedor acrescentou a bucha.").json()
    assert two["historico"][0]["autor"] == "Operador" and two["historico"][0]["tipo"] == "complementar_cotacao"
    assert all(source["arquivada_em"] is None for source in two["rodadas"][0]["fornecedores"][0]["fontes"])
    invalid = pdf_response(client, round_path, CNPJ, two["versao"], ("errado.pdf", quote_pdf(issuer_cnpj=OTHER_CNPJ)),
                           mode="corrigir", reason="Fornecedor enviou revisão.")
    assert invalid.status_code == 422
    assert client.get(path).json()["versao"] == two["versao"]
    with monkeypatch.context() as limited:
        limited.setattr(round_api, "MAX_OFFERS", 0)
        rejected = pdf_response(client, round_path, CNPJ, two["versao"], ("revisao.pdf", quote_pdf()),
                                mode="corrigir", reason="Fornecedor revisou a cotação.")
    assert rejected.status_code == 422 and "linhas cotadas" in rejected.json()["detail"]
    unchanged = client.get(path).json()
    assert unchanged["versao"] == two["versao"]
    assert unchanged["rodadas"][0]["fornecedores"][0]["fontes"] == two["rodadas"][0]["fornecedores"][0]["fontes"]
    withdrawn = event(client, round_path, CNPJ, two["versao"], "corrigir_sem_oferta", nota="Fornecedor cancelou a oferta.")
    assert withdrawn.status_code == 200, withdrawn.text
    removed = withdrawn.json()
    assert removed["rodadas"][0]["fornecedores"][0]["resposta"] == "sem_oferta"
    archived = removed["rodadas"][0]["fornecedores"][0]["fontes"]
    assert len(archived) == 2 and all(source["arquivada_em"] for source in archived)
    old = next(source for source in archived if source["arquivo_pdf"] == "original.pdf")
    assert client.get(f"{round_path}/fontes/{old['id']}").content == original
    restored = pdf_response(client, round_path, CNPJ, removed["versao"], ("restaurado.pdf", original),
                            mode="corrigir", reason="Loja recebeu a confirmação do saldo.").json()
    assert restored["historico"][0]["tipo"] == "corrigir_pdf_cotacao"
    assert "confirmação do saldo" in restored["historico"][0]["nota"]
    final = event(client, round_path, OTHER_CNPJ, restored["versao"], "sem_oferta", nota="Sem estoque.").json()
    assert [source["arquivo_pdf"] for source in final["proposta"]["fontes"]] == ["restaurado.pdf"]
    assert final["proposta"]["relatorio"]["totais_pecas"] == {"BRL": "83.80"}
    assert client.get(f"{path}/propostas/{final['proposta']['id']}/fontes/{old['id']}").status_code == 404


def test_replenishment_browser_origin_matches_loopback_for_mutations(replenishment_app):
    client, _, _ = replenishment_app
    payload = solicitation()
    for origin in ("null", "https://127.0.0.1:8000", "http://localhost:8000", "http://127.0.0.1:3000",
                   "https://compras.example"):
        assert client.post(BASE, json=payload, headers={"Origin": origin}).status_code == 403
    for site in ("cross-site", "same-site"):
        assert client.post(BASE, json=payload, headers={"Sec-Fetch-Site": site}).status_code == 403
    assert client.post(BASE, json=payload, headers={
        "Origin": LOCAL["base_url"], "Sec-Fetch-Site": "same-origin",
    }).status_code == 201
    path = prepare(client)
    started = open_round(client, path, suppliers=[CNPJ]).json()
    round_path = f"{path}/rodadas/{started['rodadas'][0]['id']}"
    files = [("cotacao.pdf", quote_pdf())]
    for headers in ({"Origin": "null"}, {"Origin": "http://127.0.0.1:3000"}, {"Sec-Fetch-Site": "cross-site"}):
        assert pdf_response(client, round_path, CNPJ, started["versao"], *files, headers=headers).status_code == 403
    assert pdf_response(client, round_path, CNPJ, started["versao"], *files, headers={
        "Origin": LOCAL["base_url"], "Sec-Fetch-Site": "same-origin",
    }).status_code == 200


def test_quotation_round_downgrade_leaves_original_replenishment(replenishment_app):
    client, db, config = replenishment_app
    path = prepare(client)
    with db.engine.begin() as connection:
        config.attributes["connection"] = connection
        command.downgrade(config, "0004")
        assert "quotation_rounds" not in inspect(connection).get_table_names()
        assert connection.scalar(text("SELECT count(*) FROM replenishments")) == 1
        assert connection.scalar(text("SELECT count(*) FROM replenishment_events")) == 1
        command.upgrade(config, "head")
    assert client.get(path).json()["rodadas"] == []


def test_quotation_round_downgrade_blocks_loss_and_requires_online_check(replenishment_app):
    client, db, config = replenishment_app
    path = prepare(client)
    started = open_round(client, path, suppliers=[CNPJ]).json()
    round_path = f"{path}/rodadas/{started['rodadas'][0]['id']}"
    original = quote_pdf()
    closed = pdf_response(client, round_path, CNPJ, started["versao"], ("cotacao.pdf", original)).json()
    proposal = closed["proposta"]
    assert action(client, path, "aprovar_proposta", closed["versao"], **approval(proposal)).status_code == 200
    with pytest.raises(RuntimeError, match="Downgrade 0005 bloqueado"), db.engine.begin() as connection:
        config.attributes["connection"] = connection
        command.downgrade(config, "0004")
    assert client.get(path).json()["status"] == "aprovada"
    assert client.get(f"{round_path}/fontes/{proposal['fontes'][0]['id']}").content == original
    virtual = StringIO()
    config.attributes.pop("connection")
    config.output_buffer = virtual
    with pytest.raises(RuntimeError, match="exige conexão"):
        command.downgrade(config, "0005:0004", sql=True)
    assert "DROP" not in virtual.getvalue()


def test_downgrade_waits_for_sqlite_writer_before_checking_evidence(replenishment_app):
    client, db, config = replenishment_app
    path = prepare(client)
    lock_attempt = Event()
    destructive = []

    def observe(conn, cursor, statement, parameters, context, executemany):
        if statement.startswith("UPDATE alembic_version SET version_num = version_num"):
            lock_attempt.set()
        if statement.lstrip().startswith(("DROP", "ALTER TABLE")):
            destructive.append(statement)

    def downgrade():
        with db.engine.begin() as connection:
            config.attributes["connection"] = connection
            command.downgrade(config, "0004")

    sa_event.listen(db.engine, "before_cursor_execute", observe)
    try:
        with ThreadPoolExecutor(max_workers=1) as executor:
            with db.transaction(write=True) as session:
                session.add(QuotationRound(reposicao_id=path.rsplit("/", 1)[-1],
                                           prazo=(datetime.now(timezone.utc) + timedelta(hours=1)).isoformat()))
                session.flush()
                migration = executor.submit(downgrade)
                assert lock_attempt.wait(8)
                with pytest.raises(TimeoutError):
                    migration.result(timeout=0.2)
                assert not destructive
            with pytest.raises(RuntimeError, match="Downgrade 0005 bloqueado"):
                migration.result(timeout=8)
    finally:
        sa_event.remove(db.engine, "before_cursor_execute", observe)
    assert not destructive
    assert client.get(path).json()["rodadas"]


def test_late_send_waits_a_full_day_before_suggesting_follow_up(replenishment_app, monkeypatch):
    client, _, _ = replenishment_app
    path = prepare(client)
    opened = open_round(client, path, suppliers=[CNPJ]).json()
    round_record = opened["rodadas"][0]
    round_path = f"{path}/rodadas/{round_record['id']}"
    deadline = datetime.fromisoformat(round_record["prazo"])
    sent_at = deadline + timedelta(minutes=30)
    monkeypatch.setattr(rounds, "now", lambda: sent_at)
    draft = client.get(path).json()["rodadas"][0]["fornecedores"][0]
    assert draft["prazo_passou"] and "quando consegue responder" in draft["rascunho_solicitacao"]
    monkeypatch.setattr(round_api, "now", lambda: sent_at)
    recorded = event(client, round_path, CNPJ, opened["versao"], "registrar_envio").json()
    supplier = recorded["rodadas"][0]["fornecedores"][0]
    fallback_due = sent_at + timedelta(hours=24)
    assert supplier["proximo_passo"] == "aguardar_resposta" and supplier["rascunho_cobranca"] is None
    assert datetime.fromisoformat(supplier["acompanhar_em"]) == fallback_due
    monkeypatch.setattr(rounds, "now", lambda: fallback_due - timedelta(seconds=1))
    assert client.get(path).json()["rodadas"][0]["fornecedores"][0]["rascunho_cobranca"] is None
    monkeypatch.setattr(rounds, "now", lambda: fallback_due)
    overdue = client.get(path).json()["rodadas"][0]["fornecedores"][0]
    assert overdue["proximo_passo"] == "copiar_cobranca"
    assert "prazo" not in overdue["rascunho_cobranca"]
