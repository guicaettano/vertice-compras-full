"""Testes de integração end-to-end dos AI Agents: coordenador→subagentes."""
from concurrent.futures import ThreadPoolExecutor
from threading import Event

import pytest
from sqlalchemy import select

from app.agents import cancel_execution, execute_agent, resume_execution
from app.agents.inventory_agent import TOOLS as INVENTORY_TOOLS
from app.models.entities import AgentExecution
from app.policies.schema import AutonomyLimits


@pytest.fixture
def test_db(agent_db, publish_test_policy):
    publish_test_policy()
    return agent_db


@pytest.fixture
def test_settings(agent_settings):
    return agent_settings


def test_coordinator_interprets_objective_and_extracts_parameters(test_db, test_settings):
    """Coordenador interpreta objetivo em linguagem natural e extrai parâmetros."""
    objetivo = "Analise o estoque da R&R Motos e compare ofertas para uma compra para 30 dias com orçamento de R$ 20 mil."
    
    result = execute_agent(
        db=test_db,
        settings=test_settings,
        agente_id="coordenador",
        objetivo=objetivo,
        autor="Teste",
    )
    
    assert result["estado"] in {"concluida", "aguardando_decisao"}
    assert result["loja_id"] == "rr-motos"
    assert result["objetivo"] == objetivo
    
    # Verificar parâmetros extraídos
    params = result["parametros"]
    assert params["orcamento_reais"] == "20000.00"
    assert params["horizonte_dias"] == 30
    assert "estoque" in params["foco"]
    assert "cotacao" in params["foco"]
    assert "comprador" in params["foco"]


def test_coordinator_delegates_to_inventory_agent_in_deterministic_mode(test_db, test_settings):
    """Coordenador aciona Agente de Estoque em modo determinístico."""
    objetivo = "Quais produtos estão em ruptura na R&R Motos?"
    
    result = execute_agent(
        db=test_db,
        settings=test_settings,
        agente_id="coordenador",
        objetivo=objetivo,
        autor="Teste",
    )
    
    assert result["estado"] in {"concluida", "aguardando_decisao"}
    assert result["modo_provedor"] == "deterministico"
    
    # Verificar que Agente de Estoque foi acionado
    assert "estoque" in result.get("resultado", {}).get("agentes_acionados", [])
    
    # Verificar ferramentas executadas
    tools_executed = [t["ferramenta"] for t in result.get("ferramentas_executadas", [])]
    assert "consultar_politicas" in tools_executed
    assert "identificar_rupturas" in tools_executed or "consultar_estoque" in tools_executed


def test_coordinator_delegates_to_sourcing_agent_when_cycle_exists(test_db, test_settings, make_purchase_cycle):
    """Coordenador aciona Agente de Cotação quando há ciclo de compra."""
    ciclo_id = make_purchase_cycle()
    result = execute_agent(
        db=test_db,
        settings=test_settings,
        agente_id="coordenador",
        objetivo="Busque ofertas para os produtos da lista.",
        ciclo_id=ciclo_id,
        autor="Teste",
    )
    assert result["estado"] in {"concluida", "aguardando_decisao"}, result
    assert result["resultado"]["agentes_acionados"] == ["cotacao"]
    assert result["resultado"]["cotacao"]["ciclo_id"] == ciclo_id


def test_coordinator_delegates_sequentially_inventory_sourcing_purchasing(test_db, test_settings, make_purchase_cycle):
    """Coordenador aciona Estoque → Cotação → Comprador em sequência."""
    objetivo = "Analise o estoque da R&R Motos, busque ofertas e prepare uma proposta de compra."
    
    result = execute_agent(
        db=test_db,
        settings=test_settings,
        agente_id="coordenador",
        objetivo=objetivo,
        autor="Teste",
        ciclo_id=make_purchase_cycle(),
    )
    
    assert result["estado"] in {"concluida", "aguardando_decisao"}
    
    # Verificar que múltiplos agentes foram acionados
    assert result["resultado"]["agentes_acionados"] == ["estoque", "cotacao", "comprador"]
    
    # Verificar checkpoint incremental
    with test_db.transaction() as session:
        checkpoint = session.get(AgentExecution, result["id"]).estado_retomada
        assert checkpoint["completed_agents"] == ["estoque", "cotacao", "comprador"]


def test_inventory_agent_identifies_shortages_and_creates_cycle(test_db, test_settings, monkeypatch):
    """Agente de Estoque identifica rupturas e cria ciclo de compra."""
    objetivo = "Identifique produtos em ruptura e prepare uma lista de compra."
    tool = INVENTORY_TOOLS["consultar_estoque"]
    handler = tool.handler
    linhas = [{"sku": "A", "descricao": "Cabo de vela", "unidade": "UN", "saldo": 0, "alvo": 4}]
    monkeypatch.setattr(tool, "handler", lambda ctx, args: handler(ctx, args.model_copy(update={"itens": linhas})))
    
    result = execute_agent(
        db=test_db,
        settings=test_settings,
        agente_id="estoque",
        objetivo=objetivo,
        loja_id="rr-motos",
        autor="Teste",
    )
    
    assert result["estado"] in {"concluida", "aguardando_decisao"}
    assert result["agente_id"] == "estoque"
    
    # Verificar ferramentas executadas
    tools = [t["ferramenta"] for t in result.get("ferramentas_executadas", [])]
    assert "consultar_politicas" in tools
    
    # Verificar resultado estruturado
    inv_result = result.get("resultado", {})
    assert "loja" in inv_result
    assert "produtos_analisados" in inv_result
    assert "evidencias" in inv_result
    assert inv_result["ciclo_id"] == result["ciclo_id"]
    assert inv_result["ciclo_id"]
    assert [row["sku"] for row in inv_result["produtos_em_ruptura"]] == ["A"]


def test_sourcing_agent_lists_suppliers_and_identifies_gaps(test_db, test_settings, make_purchase_cycle):
    """Agente de Cotação lista fornecedores e identifica lacunas."""
    objetivo = "Liste os fornecedores disponíveis e identifique produtos sem oferta."
    
    result = execute_agent(
        db=test_db,
        settings=test_settings,
        agente_id="cotacao",
        objetivo=objetivo,
        loja_id="rr-motos",
        ciclo_id=make_purchase_cycle(),
        autor="Teste",
    )
    
    assert result["estado"] in {"concluida", "aguardando_decisao"}
    assert result["agente_id"] == "cotacao"
    
    # Verificar ferramentas executadas
    tools = [t["ferramenta"] for t in result.get("ferramentas_executadas", [])]
    assert "listar_fornecedores" in tools
    
    # Verificar resultado estruturado
    src_result = result.get("resultado", {})
    assert "loja" in src_result
    assert len(src_result["fornecedores_consultados"]) == 2
    assert src_result["itens_sem_oferta"] == ["C"]


def test_purchasing_agent_simulates_scenarios_without_cycle(test_db, test_settings):
    """Agente Comprador informa que precisa de ciclo para simular."""
    objetivo = "Prepare uma proposta de compra com o menor custo."
    
    result = execute_agent(
        db=test_db,
        settings=test_settings,
        agente_id="comprador",
        objetivo=objetivo,
        loja_id="rr-motos",
        autor="Teste",
    )
    
    assert result["estado"] in {"concluida", "aguardando_decisao"}
    assert result["agente_id"] == "comprador"
    
    # Verificar que informa ausência de ciclo
    pur_result = result.get("resultado", {})
    assert pur_result.get("ciclo_id") is None
    assert "sem ciclo" in pur_result.get("justificativa_comercial", "").lower() or len(pur_result.get("pendencias", [])) > 0


def test_execution_respects_configured_limits(test_db, test_settings):
    """Execução respeita limites configurados e interrompe ao atingir."""
    objetivo = "Analise o estoque e prepare uma compra."
    
    # Limites muito baixos para forçar interrupção
    limites = AutonomyLimits(
        max_chamadas_ferramentas=3,
    )
    
    result = execute_agent(
        db=test_db,
        settings=test_settings,
        agente_id="coordenador",
        objetivo=objetivo,
        loja_id="rr-motos",
        autor="Teste",
        limites=limites,
    )
    
    assert result["estado"] == "interrompida", result
    assert result["consumo"]["chamadas_ferramentas"] == 3
    assert result["consumo"]["chamadas_modelo"] == 0


def test_execution_can_be_cancelled(test_db, test_settings, monkeypatch):
    """O cancelamento durante uma leitura impede a etapa seguinte."""
    reading, release = Event(), Event()
    tool = INVENTORY_TOOLS["consultar_estoque"]
    handler = tool.handler

    def pause(ctx, args):
        reading.set()
        assert release.wait(timeout=5)
        return handler(ctx, args)

    monkeypatch.setattr(tool, "handler", pause)
    with ThreadPoolExecutor(max_workers=1) as pool:
        future = pool.submit(execute_agent, test_db, test_settings, agente_id="estoque",
                             objetivo="Analise o estoque da R&R Motos.", autor="Teste")
        try:
            assert reading.wait(timeout=5)
            with test_db.transaction() as session:
                execution_id = session.scalar(select(AgentExecution.id))
            cancelled = cancel_execution(test_db, execution_id, autor="Teste")
        finally:
            release.set()
        finished = future.result(timeout=5)

    assert cancelled["cancelada"] is True
    assert cancelled["estado"] == "cancelada"
    assert "Cancelada por Teste" in cancelled["motivo_interrupcao"]
    assert finished["estado"] == "cancelada"
    assert "criar_lista_preliminar" not in {tool["ferramenta"] for tool in finished["ferramentas_executadas"]}


def test_execution_can_be_resumed_after_interruption(test_db, test_settings):
    """Execução interrompida pode ser retomada preservando checkpoint."""
    objetivo = "Analise o estoque da R&R Motos."
    
    # Executar com limite baixo para forçar interrupção rápida
    limites = AutonomyLimits(
        max_chamadas_ferramentas=2,
    )
    
    result = execute_agent(
        db=test_db,
        settings=test_settings,
        agente_id="coordenador",
        objetivo=objetivo,
        loja_id="rr-motos",
        autor="Teste",
        limites=limites,
    )
    
    execution_id = result["id"]
    assert result["estado"] == "interrompida"
    
    # Retomar com limites maiores
    resumed = resume_execution(
        db=test_db,
        settings=test_settings,
        execution_id=execution_id,
        autor="Teste",
        limites=AutonomyLimits(max_chamadas_ferramentas=24),
    )
    
    assert resumed["id"] == execution_id
    assert resumed["estado"] in {"concluida", "aguardando_decisao"}, resumed
    with test_db.transaction() as session:
        checkpoint = session.get(AgentExecution, execution_id).estado_retomada
        assert checkpoint["parametros"] == result["parametros"]
    assert resumed["ferramentas_executadas"][:len(result["ferramentas_executadas"])] == result["ferramentas_executadas"]


def test_idempotency_key_prevents_duplicate_executions(test_db, test_settings):
    """Chave de idempotência impede execuções duplicadas."""
    objetivo = "Analise o estoque da R&R Motos."
    idempotency_key = "test-unique-key-123"
    
    result1 = execute_agent(
        db=test_db,
        settings=test_settings,
        agente_id="estoque",
        objetivo=objetivo,
        loja_id="rr-motos",
        autor="Teste",
        idempotency_key=idempotency_key,
    )
    
    result2 = execute_agent(
        db=test_db,
        settings=test_settings,
        agente_id="estoque",
        objetivo=objetivo,
        loja_id="rr-motos",
        autor="Teste",
        idempotency_key=idempotency_key,
    )
    
    # Deve retornar a mesma execução
    assert result1["id"] == result2["id"]
    assert result1["objetivo"] == result2["objetivo"]
    assert result1["eventos"] == result2["eventos"]
    with test_db.transaction() as session:
        assert list(session.scalars(select(AgentExecution.id))) == [result1["id"]]


def test_execution_records_tools_and_evidences(test_db, test_settings):
    """Execução registra ferramentas executadas e evidências consultadas."""
    objetivo = "Analise o estoque da R&R Motos."
    
    result = execute_agent(
        db=test_db,
        settings=test_settings,
        agente_id="estoque",
        objetivo=objetivo,
        loja_id="rr-motos",
        autor="Teste",
    )
    
    assert result["estado"] in {"concluida", "aguardando_decisao"}
    
    # Verificar ferramentas executadas
    tools = result.get("ferramentas_executadas", [])
    assert len(tools) > 0
    assert all("ferramenta" in t for t in tools)
    assert all("argumentos" in t for t in tools)
    
    # Verificar evidências consultadas
    evidences = result.get("evidencias_consultadas", [])
    # Pode estar vazio se ERP indisponível, mas estrutura deve existir
    assert isinstance(evidences, list)


def test_deterministic_mode_works_without_llm(test_db, test_settings):
    """Modo determinístico funciona completamente sem modelo de linguagem."""
    test_settings = test_settings.model_copy(update={"llm_provider": "auto"})
    
    objetivo = "Analise o estoque da R&R Motos e prepare uma compra."
    
    result = execute_agent(
        db=test_db,
        settings=test_settings,
        agente_id="coordenador",
        objetivo=objetivo,
        autor="Teste",
    )
    
    assert result["estado"] in {"concluida", "aguardando_decisao"}
    assert result["modo_provedor"] == "deterministico"
    assert result["modelo"] is None
    assert result["consumo"]["chamadas_modelo"] == 0
    
    # Verificar que execução foi bem-sucedida
    assert len(result.get("ferramentas_executadas", [])) > 0
    
    # Verificar que resultado estruturado foi gerado
    res = result.get("resultado", {})
    assert "objetivo_interpretado" in res or "loja" in res


def test_agent_shares_cycle_id_across_delegations(test_db, test_settings, make_purchase_cycle):
    """Coordenador compartilha ciclo_id entre delegações aos subagentes."""
    objetivo = "Analise o estoque e busque ofertas para a R&R Motos."
    
    cycle_id = make_purchase_cycle()
    result = execute_agent(
        db=test_db,
        settings=test_settings,
        agente_id="coordenador",
        objetivo=objetivo,
        autor="Teste",
        ciclo_id=cycle_id,
    )
    
    assert result["estado"] in {"concluida", "aguardando_decisao"}
    
    final_result = result["resultado"]
    assert final_result["ciclo_id"] == cycle_id
    assert final_result["inventario"]["ciclo_id"] == cycle_id
    assert final_result["cotacao"]["ciclo_id"] == cycle_id
