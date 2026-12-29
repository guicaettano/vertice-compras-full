"""Testes do Agente de Estoque: demanda, rupturas, excessos e lista preliminar."""
import pytest

from app.agents.inventory_agent import run_inventory_agent
from app.agents.runtime import DeterministicProvider
from app.workflows.purchase_cycle import get_cycle


@pytest.fixture
def test_context(make_agent_context, publish_test_policy):
    publish_test_policy(orcamento_centavos=2_000_000)
    return make_agent_context("estoque")


@pytest.fixture
def inventory_rows():
    return [
        {"sku": "ZERO", "descricao": "Cabo de vela Uno Fire", "saldo": 0, "alvo": 10,
         "vendas_janela": 0, "unidade": "UN", "marca": "Bosch", "referencia": "FX-20"},
        {"sku": "BAIXO", "descricao": "Bucha da bandeja Uno", "saldo": 1, "alvo": 12, "unidade": "UN"},
        {"sku": "EXCESSO", "descricao": "Pastilha de freio", "saldo": 20, "alvo": 8, "unidade": "UN"},
    ]


def test_inventory_agent_consults_policy_first(test_context):
    """Agente de Estoque consulta política da loja como primeira ação."""
    provider = DeterministicProvider()
    
    report = run_inventory_agent(
        test_context,
        provider,
        "Analise o estoque da R&R Motos.",
    )
    
    # Verificar que consultar_politicas foi executada
    tools = [t["ferramenta"] for t in test_context.executed_tools]
    assert "consultar_politicas" in tools
    assert tools.index("consultar_politicas") == 0  # Primeira ferramenta


def test_inventory_agent_identifies_shortages_when_stock_zero(test_context, inventory_rows):
    """Agente identifica rupturas quando saldo está zerado."""
    provider = DeterministicProvider()
    
    report = run_inventory_agent(
        test_context,
        provider,
        "Identifique produtos em ruptura.",
        params={"itens": inventory_rows},
    )
    
    tools = [t["ferramenta"] for t in test_context.executed_tools]
    assert "identificar_rupturas" in tools
    
    # Verificar estrutura do relatório
    assert report.loja == "rr-motos"
    assert [row["sku"] for row in report.produtos_em_ruptura] == ["ZERO"]
    assert [row["sku"] for row in report.produtos_em_risco] == ["BAIXO"]


def test_inventory_agent_identifies_excess_stock(test_context, inventory_rows):
    """Agente identifica excessos de estoque."""
    provider = DeterministicProvider()
    
    report = run_inventory_agent(
        test_context,
        provider,
        "Identifique produtos com excesso de estoque.",
        params={"itens": inventory_rows},
    )
    
    tools = [t["ferramenta"] for t in test_context.executed_tools]
    assert "identificar_excesso" in tools
    
    assert [(row["sku"], row["excesso"]) for row in report.produtos_com_excesso] == [("EXCESSO", 12)]


def test_inventory_agent_calculates_needs_and_priorities(test_context, inventory_rows):
    """Agente calcula necessidades e prioriza por ruptura."""
    provider = DeterministicProvider()
    
    report = run_inventory_agent(
        test_context,
        provider,
        "Calcule as necessidades de reposição priorizando rupturas.",
        params={"itens": inventory_rows},
    )
    
    tools = [t["ferramenta"] for t in test_context.executed_tools]
    assert "calcular_necessidades" in tools
    
    assert [(row["sku"], row["prioridade"]) for row in report.necessidades_priorizadas[:2]] == [
        ("ZERO", 1), ("BAIXO", 2),
    ]
    assert report.quantidades_sugeridas == [{"sku": "ZERO", "quantidade": 10}, {"sku": "BAIXO", "quantidade": 11}]


def test_inventory_agent_checks_open_orders(test_context):
    """Agente consulta pedidos abertos antes de calcular necessidades."""
    provider = DeterministicProvider()
    
    report = run_inventory_agent(
        test_context,
        provider,
        "Verifique se há pedidos em aberto e calcule necessidades.",
    )
    
    tools = [t["ferramenta"] for t in test_context.executed_tools]
    assert "consultar_pedidos_abertos" in tools


def test_inventory_agent_fallback_to_recommendations_when_erp_unavailable(test_context):
    """Agente usa recomendações quando ERP está indisponível."""
    provider = DeterministicProvider()
    
    # Em modo determinístico sem dados locais, tenta consultar recomendações
    report = run_inventory_agent(
        test_context,
        provider,
        "Analise o estoque mesmo se o ERP estiver indisponível.",
    )
    
    tools = [t["ferramenta"] for t in test_context.executed_tools]
    assert tools.index("consultar_estoque") < tools.index("consultar_recomendacoes")
    assert {"erp_indisponivel", "recomendacoes_indisponiveis"}.issubset(row["tipo"] for row in report.pendencias)


def test_inventory_agent_investigates_sales_history_for_zero_stock(test_context, inventory_rows):
    """Agente investiga histórico de vendas para produto zerado."""
    provider = DeterministicProvider()
    
    # Quando há itens e necessidade de investigar disponibilidade
    report = run_inventory_agent(
        test_context,
        provider,
        "Investigue produtos zerados para confirmar ruptura ou falta de demanda.",
        params={"itens": inventory_rows, "janela_vendas_dias": 60},
    )
    
    args_by_tool = {tool["ferramenta"]: tool["argumentos"] for tool in test_context.executed_tools}
    assert args_by_tool["consultar_vendas"]["dias"] == 60
    assert args_by_tool["consultar_devolucoes"]["dias"] == 60
    assert any(row["tipo"] == "investigar_ruptura_falsa" and row["sku"] == "ZERO" for row in report.pendencias)


def test_inventory_agent_respects_budget_parameter(test_context, inventory_rows):
    """Agente respeita orçamento informado no objetivo."""
    provider = DeterministicProvider()
    
    report = run_inventory_agent(
        test_context,
        provider,
        "Prepare uma lista com orçamento de R$ 10 mil.",
        params={"orcamento_reais": "10000.00", "itens": inventory_rows},
    )
    
    assert report.ciclo_id
    with test_context.db.transaction() as session:
        cycle = get_cycle(session, report.ciclo_id)
        assert cycle.leitura["orcamento"] == "10000.00"
        assert cycle.leitura["linhas"][0]["referencia"] == "FX-20"


def test_inventory_agent_respects_horizon_parameter(test_context):
    """Agente respeita horizonte de dias informado."""
    provider = DeterministicProvider()
    
    report = run_inventory_agent(
        test_context,
        provider,
        "Prepare uma compra para 60 dias.",
        params={"horizonte_dias": 60},
    )
    
    # Verificar que período analisado menciona o horizonte
    assert report.periodo_analisado.startswith("60 dias")


def test_inventory_agent_next_actions_suggest_sourcing_when_cycle_created(test_context, inventory_rows):
    """Agente sugere Cotação como próxima ação quando ciclo é criado."""
    provider = DeterministicProvider()
    
    # Em cenário ideal onde dados existem e ciclo é criado
    report = run_inventory_agent(
        test_context,
        provider,
        "Prepare uma lista de compra completa.",
        params={"itens": inventory_rows},
    )
    
    assert report.ciclo_id
    assert any("Cotação" in action for action in report.proximas_acoes)


def test_inventory_agent_next_actions_suggest_import_when_no_data(test_context):
    """Agente sugere importar dados quando não há estoque disponível."""
    provider = DeterministicProvider()
    
    # Sem dados locais e ERP indisponível
    report = run_inventory_agent(
        test_context,
        provider,
        "Analise o estoque.",
    )
    
    assert report.produtos_analisados == 0
    assert any("Importar" in action for action in report.proximas_acoes)


def test_inventory_agent_records_evidences(test_context):
    """Agente registra evidências consultadas."""
    provider = DeterministicProvider()
    
    report = run_inventory_agent(
        test_context,
        provider,
        "Analise o estoque e documente todas as evidências.",
    )
    
    # Deve ter evidências registradas no contexto
    assert len(test_context.evidences) > 0
    assert len(report.evidencias) > 0


def test_inventory_agent_handles_missing_stock_data_gracefully(test_context):
    """Agente trata ausência de dados de estoque sem falhar."""
    provider = DeterministicProvider()
    
    # Executar sem dados disponíveis
    report = run_inventory_agent(
        test_context,
        provider,
        "Analise o estoque mesmo sem dados disponíveis.",
    )
    
    # Deve completar sem erro
    assert report.loja == "rr-motos"
    # Pode ter pendências mas não deve falhar
    assert isinstance(report.pendencias, list)


def test_inventory_agent_respects_permission_to_create_list(test_context, inventory_rows):
    """Agente respeita permissão para criar lista preliminar."""
    # Desabilitar permissão
    test_context.policy.permissoes_agentes.estoque_criar_lista = False
    
    provider = DeterministicProvider()
    
    report = run_inventory_agent(
        test_context,
        provider,
        "Crie uma lista de compra.",
        params={"itens": inventory_rows},
    )
    
    # Não deve ter criado ciclo se permissão desabilitada
    tools = [t["ferramenta"] for t in test_context.executed_tools]
    assert "criar_lista_preliminar" not in tools
    assert report.ciclo_id is None
    assert any(row["tipo"] == "criacao_lista_desabilitada" for row in report.pendencias)
