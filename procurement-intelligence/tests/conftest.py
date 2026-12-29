"""Fixtures descartáveis para os contratos e a execução dos agentes."""
from datetime import UTC, datetime, timedelta

import httpx
import pytest

from app.agents.context import AgentContext
from app.catalog.stock_erp import ERPUnavailable
from app.config import Settings
from app.models.database import Database
from app.models.entities import AgentExecution, Base, ReplenishmentSupplier
from app.policies.schema import StorePolicySchema
from app.policies.service import create_policy_draft, get_active_policy, publish_policy
from app.workflows import purchase_cycle, sourcing

SUPPLIER_A = "12345678000195"
SUPPLIER_B = "11222333000181"
PURCHASE_LINES = [
    dict(sku="A", descricao="Cabo de vela Uno Fire", unidade="UN", saldo=0, alvo=10,
         prioridade=1, marca="Bosch", referencia="FX-20", custo_referencia="8.00"),
    dict(sku="B", descricao="Bucha da bandeja Uno", unidade="UN", saldo=5, alvo=20,
         prioridade=2, marca="Axios", referencia="AX-10"),
    dict(sku="C", descricao="Pastilha de freio dianteira", unidade="UN", saldo=0, alvo=3,
         prioridade=1, marca="TRW", referencia="PF-44"),
]


@pytest.fixture(autouse=True)
def isolate_live_credentials(monkeypatch):
    for key in (
        "OPENAI_API_KEY", "PROCUREMENT_LLM_API_KEY", "PROCUREMENT_LLM_URL",
        "PROCUREMENT_LLM_MODEL", "PROCUREMENT_LLM_PROVIDER",
    ):
        monkeypatch.delenv(key, raising=False)

    send = httpx.HTTPTransport.handle_request
    async_send = httpx.AsyncHTTPTransport.handle_async_request

    def reject_model_endpoint(request):
        if request.url.path.rstrip("/").endswith(("/responses", "/chat/completions")):
            raise AssertionError("Use MockTransport ou o provedor simulado em testes de IA.")

    def guarded_send(transport, request):
        reject_model_endpoint(request)
        return send(transport, request)

    async def guarded_async_send(transport, request):
        reject_model_endpoint(request)
        return await async_send(transport, request)

    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", guarded_send)
    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", guarded_async_send)


@pytest.fixture
def agent_settings(tmp_path):
    return Settings(
        data_dir=tmp_path,
        database_url=f"sqlite:///{(tmp_path / 'agents.db').as_posix()}",
        llm_provider="deterministico",
    )


@pytest.fixture
def agent_db(agent_settings, monkeypatch):
    from app.agents.tools import inventory

    def erp_unavailable(_env_file):
        raise ERPUnavailable("ERP simulado indisponível.")

    monkeypatch.setattr(inventory, "source_client", erp_unavailable)
    db = Database(agent_settings)
    Base.metadata.create_all(db.engine)
    yield db
    db.engine.dispose()


@pytest.fixture
def publish_test_policy(agent_db):
    def publish(loja_id="rr-motos", **values):
        policy = StorePolicySchema(loja_id=loja_id, **values)
        with agent_db.transaction(write=True) as session:
            draft = create_policy_draft(session, loja_id, policy, "Operador de teste")
            return publish_policy(session, draft["id"], "Aprovador de teste")
    return publish


@pytest.fixture
def make_agent_context(agent_db, agent_settings):
    def make(agente_id, *, ciclo_id=None, loja_id="rr-motos"):
        with agent_db.transaction(write=True) as session:
            policy = StorePolicySchema.model_validate(get_active_policy(session, loja_id)["parametros"])
            execution = AgentExecution(
                loja_id=loja_id, ciclo_id=ciclo_id, agente_id=agente_id, objetivo="Teste",
                estado="executando", modo_provedor="deterministico", etapa_atual="teste",
                parametros={}, autor="Teste",
            )
            session.add(execution)
            session.flush()
        return AgentContext(
            db=agent_db, settings=agent_settings, execution_id=execution.id, loja_id=loja_id,
            autor="Teste", policy=policy, limits=policy.limites_autonomia,
            provider_mode="deterministico", ciclo_id=ciclo_id,
        )
    return make


@pytest.fixture
def make_purchase_cycle(agent_db, agent_settings):
    def make(*, key="ciclo-teste", loja_id="rr-motos", with_offers=True, **options):
        with agent_db.transaction(write=True) as session:
            cycle = purchase_cycle.create_cycle(session, purchase_cycle.CycleInput(
                loja_id=loja_id, autor="Teste", linhas=PURCHASE_LINES, **options,
            ), key)
            if not with_offers:
                return cycle.id

            for cnpj, nome in ((SUPPLIER_A, "Fornecedor A"), (SUPPLIER_B, "Fornecedor B")):
                if not session.get(ReplenishmentSupplier, cnpj):
                    session.add(ReplenishmentSupplier(cnpj=cnpj, nome=nome))
            session.flush()
            purchase_cycle.freeze(session, cycle, purchase_cycle.Command(
                versao_esperada=cycle.versao, autor="Teste",
            ))
            state = purchase_cycle.view(session, cycle)
            purchase_cycle.open_round(session, cycle, purchase_cycle.OpenRound(
                versao_esperada=state["versao"], versao_reposicao=state["versao_reposicao"],
                autor="Teste", fornecedores_cnpj=[SUPPLIER_A, SUPPLIER_B],
                prazo=datetime.now(UTC) + timedelta(days=2),
            ))
            for cnpj, corpo in (
                (SUPPLIER_A, [
                    "A;Cabo de vela Uno Fire;UN;1;10;10;0;0;Bosch;FX-20;2099-01-01",
                    "B;Bucha da bandeja Uno;UN;1;15;9;0;0;Axios;AX-10;2099-01-01",
                    "C;Pastilha de freio traseira;UN;1;3;7;0;0;TRW;PF-44;2099-01-01",
                ]),
                (SUPPLIER_B, [
                    "A;Cabo de vela Uno Fire;UN;1;4;11;0;0;Bosch;FX-20;2099-01-01",
                ]),
            ):
                state = purchase_cycle.view(session, cycle)
                content = (
                    "cnpj;sku;descricao;unidade;embalagem;saldo;preco;frete;"
                    "outros_custos;marca;referencia;validade\n"
                    + "\n".join(f"{cnpj};{row}" for row in corpo)
                ).encode()
                evidence = sourcing.table_rows("cotacao.csv", content, cnpj)
                sourcing.receive(
                    session, cycle.rodada_id, purchase_cycle.Calculate(
                        versao_esperada=state["versao"], versao_reposicao=state["versao_reposicao"],
                        autor="Teste",
                    ), cnpj, "cotacao.csv", content, "tabela", evidence, agent_settings,
                )
            return cycle.id
    return make
