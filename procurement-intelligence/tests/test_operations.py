from app import operations
from tests.test_replenishment import replenishment_app

BASE = "/api/compras/v1"


def trigger(store="rr-motos"):
    return {"sincronizacao": "2026-12-10T13:00Z",
            "leitura": {"loja_id": store, "autor": "Operador", "modo": "erp",
                        "linhas": [{"sku": "0001", "descricao": "Cabo Bosch FX-20",
                                    "unidade": "UN", "saldo": 2, "alvo": 10}] }}


def test_retomada_e_idempotencia(replenishment_app):
    client, db, _ = replenishment_app
    url = BASE + "/sincronizacoes"
    body = trigger()
    first = client.post(url, json=body)
    assert first.status_code == 202, first.text
    identifier = first.json()["id"]
    assert client.post(url, json=body).json()["id"] == identifier
    body["leitura"]["linhas"][0]["saldo"] = 4
    assert client.post(url, json=body).status_code == 409
    _, attempt, data = operations.claim(db)
    assert not operations.process_one(db)
    with db.transaction(write=True) as session:
        session.get(operations.Run, identifier).lease = 0
    db.engine.dispose()
    assert operations.process_one(db)
    operations.finish(db, identifier, attempt, None)
    receipt = client.get(BASE + "/execucoes/" + identifier).json()
    assert receipt["estado"] == "concluida", receipt
    cycle = receipt["resultado"]["ciclo_id"]
    assert client.get(BASE + "/ciclos/" + cycle).status_code == 200
    assert client.post(url, json=data).json()["resultado"]["ciclo_id"] == cycle
    assert not operations.process_one(db)


def test_pausa_e_isolamento(replenishment_app, monkeypatch):
    client, db, _ = replenishment_app
    url = BASE + "/sincronizacoes"
    pause = url + "/rr-motos/pausa"
    assert client.put(pause, params={"ativa": True}).is_success
    assert client.post(url, json=trigger()).status_code == 409
    assert client.post(url, json=trigger("rr-autopecas")).status_code == 202
    assert client.put(pause, params={"ativa": False}).is_success
    assert client.post(url, json=trigger()).status_code == 202
    real = operations.create_cycle

    def flaky(session, payload, key):
        if payload.loja_id == "rr-autopecas":
            raise ValueError("Falha isolada")
        return real(session, payload, key)

    monkeypatch.setattr(operations, "create_cycle", flaky)
    assert operations.process_one(db)
    assert operations.process_one(db)
    for store, state in [("rr-autopecas", "pendente"), ("rr-motos", "concluida")]:
        runs = client.get(BASE + "/execucoes", params={"loja": store}).json()
        assert len(runs) == 1 and runs[0]["estado"] == state


def test_captura_simulada(replenishment_app, monkeypatch):
    client, db, _ = replenishment_app
    source = {"loja": "rr-motos", "calculated_at": "2026-12-10T13:00Z", "exportadas": 1,
              "recomendacoes": 1}
    export = {"avisos": ["Leitura incompleta"], "origem": source,
              "csv": "sku;unidade;descricao;estoque_atual;estoque_alvo;custo_referencia;"
                     "erp_provider;erp_external_id;calculado_em;sincronizado_em\n"
                     "0001;UN;Cabo Bosch;2;10;8.25;cci;135;2026-12-10;2026-12-10\n"}
    monkeypatch.setattr(operations, "erp_stock", lambda *args: export)
    assert operations.capture(db, None, "rr-motos") == "revisao"
    assert not operations.process_one(db)
    export["avisos"].clear()
    assert operations.capture(db, None, "rr-motos") == "pendente"
    assert operations.process_one(db)
    assert operations.capture(db, None, "rr-motos") == "concluida"
    source["calculated_at"] = "2026-12-11T13:00Z"
    assert operations.capture(db, None, "rr-motos") == "pendente"
    assert operations.process_one(db)
    rows = client.get(BASE + "/execucoes?loja=rr-motos").json()
    conflict = next(row for row in rows if row["estado"] == "revisao")
    assert conflict["resultado"]["sobreposicoes"][0]["sku"] == "0001"
