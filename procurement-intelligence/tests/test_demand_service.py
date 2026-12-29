"""Exercita a fronteira de serviço e o fluxo de demanda em banco descartável."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import nullcontext
from datetime import timedelta
from threading import Barrier
from time import monotonic, sleep

import pytest
from alembic import command
from alembic.config import Config
from fastapi.testclient import TestClient
from pydantic import ValidationError
from sqlalchemy import func, inspect, select

from app.application import demand_jobs
from app.application.demand import AnalyzeDemandInput
from app.application.demand_commands import run_analysis
from app.config import ROOT, Settings
from app.main import create_app
from app.models.entities import DailyPurchaseList, DemandJob, PurchaseCycle, StorePolicyVersion, now
from app.storage.repositories import Conflict
from tests.test_daily_lists import erp
from tests.test_direct_comparison import BASE, csv
from tests.test_replenishment import LOCAL, replenishment_app

API = "/api/compras/v1"
TOKEN = "test-service-token" + "A" * 32
HEADERS = {
    "authorization": f"Bearer {TOKEN}", "x-procurement-store": "rr-motos",
    "x-procurement-actor": "Operador do teste",
}
PAYLOAD = {"loja_id": "rr-motos", "modo": "erp_automatico", "autor": "Operador do teste", "janela_dias": 30}


@pytest.fixture
def service_app(tmp_path, monkeypatch):
    app = create_app(Settings(data_dir=tmp_path, demand_service_only=True, demand_service_token=TOKEN))
    config = Config(str(ROOT / "alembic.ini"))
    config.set_main_option("script_location", str(ROOT / "migrations"))
    with app.state.database.engine.begin() as connection:
        config.attributes["connection"] = connection
        command.upgrade(config, "head")

    routes = "app.api.purchase_cycle_routes"
    monkeypatch.setattr(f"{routes}.list_sales", lambda settings, store, *args, **kwargs: {"store": store.alias})
    monkeypatch.setattr(f"{routes}.list_stock", lambda path, store, page: {"store": store.alias})
    monkeypatch.setattr("app.api.stock_replenishment_routes.source_client", lambda path: nullcontext(object()))
    monkeypatch.setattr("app.api.stock_replenishment_routes.resolve_store", lambda client, store: store.alias)
    return app


@pytest.fixture
def service(service_app):
    with TestClient(service_app, base_url="https://procurement.test") as client:
        yield client


def test_hosted_mode_requires_token():
    with pytest.raises(ValidationError):
        Settings(demand_service_only=True)
    with pytest.raises(ValidationError):
        Settings(demand_service_token=TOKEN)


@pytest.mark.parametrize("path,extra", [
    ("estoque", ""), ("vendas", "&mes=2026-11"), ("configuracoes", ""),
])
def test_service_read_checks_token_and_exact_store(service, path, extra):
    url = f"{API}/{path}?loja_id=rr-motos{extra}"
    assert service.get(url).status_code == 401
    assert service.get(url, headers={**HEADERS, "authorization": "Bearer invalid"}).status_code == 401
    assert service.get(url + "&loja_id=rr-autopecas", headers=HEADERS).status_code == 403
    assert service.get(url.replace("rr-motos", "rr-autopecas"), headers=HEADERS).status_code == 403
    response = service.get(url, headers=HEADERS)
    assert response.status_code == 200, response.text
    assert response.headers["Cache-Control"] == "private, no-store"
    if path == "configuracoes":
        assert [store["id"] for store in response.json()["lojas"]] == ["rr-motos"]
    else:
        assert response.json() == {"store": "rr-motos"}


def test_hosted_comparison_is_scoped_to_a_store_and_operator(service):
    url = f"{API}/cotacoes/comparar?loja_id=rr-motos"
    assert service.get(url, headers=HEADERS).status_code == 404
    assert service.post(url).status_code == 401
    assert service.post(url, headers={**HEADERS, "x-procurement-actor": ""}).status_code == 403
    assert service.post(url, headers={**HEADERS, "x-procurement-store": "rr-autopecas"}).status_code == 403
    assert service.post(url + "&loja_id=rr-autopecas", headers=HEADERS).status_code == 403
    assert service.post(url, headers=HEADERS, json={}).status_code == 415
    assert service.post(url, files=[csv([BASE])], headers={
        **HEADERS, "content-length": str(21 * 1024 * 1024 + 1),
    }).status_code == 413
    response = service.post(
        url, files=[csv([BASE + (" " * 70000)]), csv([BASE.replace(";25;", ";23;")])],
        data={"fornecedores": ["Loja A", "Loja B"]}, headers=HEADERS,
    )
    assert response.status_code == 200, response.text
    assert response.headers["Cache-Control"] == "private, no-store"
    assert response.json()["fornecedores"][0]["fornecedor"] == "Loja B"


def test_service_analysis_checks_payload_scope_and_preserves_idempotency(service, erp):
    url = f"{API}/ciclos/analisar"
    headers = {**HEADERS, "Idempotency-Key": "embed-test"}
    latest_url = f"{API}/ciclos/analises/atual?loja_id=rr-motos"
    assert service.get(latest_url, headers=headers).json() is None
    assert service.post(url, json=PAYLOAD).status_code == 401
    assert service.post(url, json={**PAYLOAD, "loja_id": "rr-autopecas"}, headers=headers).status_code == 403
    assert service.post(url, json={**PAYLOAD, "autor": "Outro operador"}, headers=headers).status_code == 403
    assert service.post(url, json={**PAYLOAD, "demonstracao": True}, headers=headers).status_code == 422
    assert service.post(url, json={**PAYLOAD, "autor": "A" * 70000}, headers=headers).status_code == 413
    assert erp["calls"] == []
    result = service.post(url, json=PAYLOAD, headers=headers)
    assert result.status_code == 202, result.text
    job_id = result.json()["id"]
    retry = service.post(url, json=PAYLOAD, headers=headers)
    assert retry.status_code == 202
    assert retry.json()["id"] == job_id
    assert service.post(url, json={**PAYLOAD, "janela_dias": 60}, headers=headers).status_code == 409
    result_url = f"{API}/ciclos/analises/{job_id}?loja_id=rr-motos"
    assert service.get(result_url, headers={**headers, "x-procurement-actor": "Outro operador"}).status_code == 404
    assert service.get(result_url.replace("rr-motos", "rr-autopecas"), headers=headers).status_code == 403
    assert service.get(
        result_url.replace("rr-motos", "rr-autopecas"), headers={**headers, "x-procurement-store": "rr-autopecas"},
    ).status_code == 404
    completed = await_result(service, result_url, headers)
    assert completed["status"] == "concluida", completed
    assert completed["resultado"]["loja_id"] == "rr-motos"
    assert completed["resultado"]["linhas"][0]["vendas_periodo"] == 10
    assert service.get(latest_url, headers=headers).json() == {"id": job_id, "status": "concluida"}
    assert service.get(latest_url, headers={**headers, "x-procurement-actor": "Outro operador"}).json() is None
    assert erp["calls"] == [("rr-motos", 30)]


def await_result(service, path, headers):
    deadline = monotonic() + 5
    while monotonic() < deadline:
        response = service.get(path, headers=headers)
        assert response.status_code == 200, response.text
        if response.json()["status"] in {"concluida", "falhou"}:
            return response.json()
        sleep(0.05)
    pytest.fail("O worker não encerrou a análise.")


def test_erp_failure_is_visible_to_authorized_operator(service, erp):
    erp["error"] = True
    headers = {**HEADERS, "Idempotency-Key": "failed-analysis"}
    response = service.post(f"{API}/ciclos/analisar", json=PAYLOAD, headers=headers)
    assert response.status_code == 202
    job_id = response.json()["id"]
    assert await_result(service, f"{API}/ciclos/analises/{job_id}?loja_id=rr-motos", headers) == {
        "id": job_id, "status": "falhou", "detail": "Consulta indisponível",
    }


def test_concurrent_submissions_replay_same_job_and_limit_active_jobs(service_app):
    db = service_app.state.database
    payload = AnalyzeDemandInput.model_validate(PAYLOAD)
    ready = Barrier(2)

    def submit():
        ready.wait(timeout=5)
        return demand_jobs.submit(db, payload, "duplicate")

    with ThreadPoolExecutor(max_workers=2) as executor:
        first = executor.submit(submit)
        second = executor.submit(submit)
        assert first.result() == second.result()
    with pytest.raises(Conflict, match="andamento"):
        demand_jobs.submit(db, payload, "another-key")
    other = demand_jobs.submit(db, payload.model_copy(update={"autor": "Outro operador"}), "duplicate")
    assert other["id"] != first.result()["id"]
    for index in range(demand_jobs.MAX_ACTIVE_JOBS - 2):
        demand_jobs.submit(db, payload.model_copy(update={"autor": f"Operador {index}"}), "duplicate")
    with pytest.raises(Conflict, match="fila"):
        demand_jobs.submit(db, payload.model_copy(update={"autor": "Operador em espera"}), "duplicate")
    assert demand_jobs.submit(db, payload, "duplicate") == first.result()


def test_expired_worker_cannot_write_cycle_or_overwrite_result(service_app, erp):
    db = service_app.state.database
    job_id = demand_jobs.submit(db, AnalyzeDemandInput.model_validate(PAYLOAD), "restart-test")["id"]
    old = demand_jobs.claim(db)
    assert old.id == job_id
    with db.transaction(write=True) as session:
        session.get(DemandJob, job_id).lease_ate = now() - timedelta(seconds=1)
    replacement = demand_jobs.claim(db)
    assert replacement.id == job_id
    assert replacement.lease != old.lease
    demand_jobs.execute(db, service_app.state.settings, old)
    assert erp["calls"] == [("rr-motos", 30)]
    with db.transaction() as session:
        assert session.scalar(select(func.count()).select_from(PurchaseCycle)) == 0
    lines = [{"sku": str(index)} for index in range(251)]
    with pytest.raises(ValueError, match="resultado ou o erro"):
        demand_jobs.finish(db, replacement)
    with pytest.raises(ValueError, match="resultado ou o erro"):
        demand_jobs.finish(db, replacement, result={"linhas": lines}, error="Inconsistente")
    demand_jobs.finish(db, replacement, result={"linhas": lines, "resumo": {"produtos_com_necessidade": 7}})
    demand_jobs.finish(db, old, error="Falha da execução anterior.")
    client = TestClient(service_app, base_url="https://procurement.test")
    path = f"{API}/ciclos/analises/{job_id}?loja_id=rr-motos"
    for page, expected in [(1, lines[:250]), (2, lines[250:])]:
        response = client.get(f"{path}&pagina={page}", headers=HEADERS)
        assert response.status_code == 200, response.text
        assert response.json() == {
            "id": job_id, "status": "concluida", "pagina": page, "total_paginas": 2, "total_linhas": 251,
            "resultado": {"linhas": expected, "resumo": {"produtos_com_necessidade": 7}},
        }
    assert client.get(path + "&pagina=3", headers=HEADERS).status_code == 404


def test_worker_recovers_cycle_committed_before_job_completion(service_app, erp):
    db, settings = service_app.state.database, service_app.state.settings
    payload = AnalyzeDemandInput.model_validate(PAYLOAD)
    job_id = demand_jobs.submit(db, payload, "committed-cycle-test")["id"]
    old = demand_jobs.claim(db)
    assert old.id == job_id
    original = run_analysis(payload, db, settings, f"demand-service-{old.id}")
    with db.transaction(write=True) as session:
        session.get(DemandJob, job_id).lease_ate = now() - timedelta(seconds=1)
    replacement = demand_jobs.claim(db)
    demand_jobs.execute(db, settings, replacement)
    job = demand_jobs.status(db, job_id, payload.loja_id, payload.autor)
    assert job["status"] == "concluida"
    assert job["resultado"]["id"] == original["id"]
    assert erp["calls"] == [("rr-motos", 30)]
    with db.transaction() as session:
        assert session.scalar(select(func.count()).select_from(PurchaseCycle)) == 1


def test_purchase_write_rolls_back_if_job_result_cannot_be_saved(service_app, erp, monkeypatch):
    db, settings = service_app.state.database, service_app.state.settings
    payload = AnalyzeDemandInput.model_validate(PAYLOAD)
    job_id = demand_jobs.submit(db, payload, "atomic-outcome-test")["id"]
    job = demand_jobs.claim(db)
    original = demand_jobs.set_outcome

    def fail_result_write(current, *, result=None, error=None):
        if result is not None:
            raise RuntimeError("Simula falha ao gravar resultado depois do ciclo")
        original(current, error=error)

    monkeypatch.setattr(demand_jobs, "set_outcome", fail_result_write)
    demand_jobs.execute(db, settings, job)
    assert demand_jobs.status(db, job_id, payload.loja_id, payload.autor)["status"] == "falhou"
    assert erp["calls"] == [("rr-motos", 30)]
    with db.transaction() as session:
        assert session.scalar(select(func.count()).select_from(PurchaseCycle)) == 0


def test_relative_downgrade_removes_only_empty_demand_queue(replenishment_app, erp):
    client, db, config = replenishment_app
    result = run_analysis(AnalyzeDemandInput.model_validate(PAYLOAD), db, client.app.state.settings, "legacy-evidence")
    with db.engine.begin() as connection:
        config.attributes["connection"] = connection
        command.downgrade(config, "-1")
        assert not inspect(connection).has_table("demand_jobs")
        assert connection.exec_driver_sql("SELECT version_num FROM alembic_version").scalar_one() == "0008_daily_purchase_lists"
    with db.transaction() as session:
        assert session.get(DailyPurchaseList, PAYLOAD["loja_id"]).ciclo_id == result["id"]


def test_relative_downgrade_preserves_policy_outside_its_revision_plan(replenishment_app):
    _, db, config = replenishment_app
    with db.transaction(write=True) as session:
        policy = StorePolicyVersion(
            loja_id="rr-motos", versao=1, estado="rascunho", parametros={},
            autor="Operador", resumo_sha256="a" * 64,
        )
        session.add(policy)
        session.flush()
        policy_id = policy.id
    with db.engine.begin() as connection:
        config.attributes["connection"] = connection
        command.downgrade(config, "-2")
        tables = inspect(connection).get_table_names()
        assert "demand_jobs" not in tables
        assert "daily_purchase_lists" not in tables
        assert connection.exec_driver_sql("SELECT version_num FROM alembic_version").scalar_one() == "0007_agents_memory_policies"
    with db.transaction() as session:
        assert session.get(StorePolicyVersion, policy_id).autor == "Operador"
    with pytest.raises(RuntimeError, match="Downgrade 0007 bloqueado"), db.engine.begin() as connection:
        config.attributes["connection"] = connection
        command.downgrade(config, "-1")


def test_service_blocks_out_of_scope_routes_even_on_loopback(service):
    local = TestClient(service.app, **LOCAL)
    for client in (service, local):
        for path in ("/docs", "/integracoes/erp", "/reposicoes", f"{API}/ciclos", f"{API}/ciclos/lista-ativa"):
            assert client.get(path, headers=HEADERS).status_code == 404
        assert client.post(f"{API}/ciclos", json=PAYLOAD, headers=HEADERS).status_code == 404
        assert client.get(f"{API}/estoque?loja_id=rr-motos").status_code == 401


def test_default_app_rejects_service_headers_off_loopback(tmp_path):
    client = TestClient(create_app(Settings(data_dir=tmp_path)), base_url="https://procurement.test")
    assert client.get(f"{API}/estoque?loja_id=rr-motos", headers=HEADERS).status_code == 403
