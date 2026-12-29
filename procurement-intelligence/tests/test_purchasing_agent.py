"""Testes do Agente Comprador: cenários, orçamento, mínimos e propostas."""
import pytest

from app.agents.purchasing_agent import run_purchasing_agent
from app.agents.runtime import DeterministicProvider
from app.models.entities import Replenishment
from app.workflows.purchase_cycle import get_cycle


@pytest.fixture
def test_context_with_offers(make_agent_context, make_purchase_cycle, publish_test_policy):
    publish_test_policy(orcamento_centavos=5_000_000)
    cycle_id = make_purchase_cycle(orcamento="50000.00")
    return make_agent_context("comprador", ciclo_id=cycle_id), cycle_id


def test_purchasing_agent_consults_eligible_offers_first(test_context_with_offers):
    """Agente Comprador consulta ofertas elegíveis como primeira ação."""
    ctx, cycle_id = test_context_with_offers
    provider = DeterministicProvider()
    
    report = run_purchasing_agent(
        ctx,
        provider,
        "Prepare uma proposta de compra.",
    )
    
    tools = [t["ferramenta"] for t in ctx.executed_tools]
    assert "consultar_ofertas_elegiveis" in tools
    assert tools.index("consultar_ofertas_elegiveis") == 0


def test_purchasing_agent_compares_prices(test_context_with_offers):
    """Agente compara preços das ofertas disponíveis."""
    ctx, cycle_id = test_context_with_offers
    provider = DeterministicProvider()
    
    report = run_purchasing_agent(
        ctx,
        provider,
        "Compare os preços e identifique o melhor fornecedor.",
    )
    
    tools = [t["ferramenta"] for t in ctx.executed_tools]
    assert "comparar_precos" in tools


def test_purchasing_agent_checks_commercial_conditions(test_context_with_offers):
    """Agente consulta condições comerciais (prazos, fretes, mínimos)."""
    ctx, cycle_id = test_context_with_offers
    provider = DeterministicProvider()
    
    report = run_purchasing_agent(
        ctx,
        provider,
        "Verifique as condições comerciais dos fornecedores.",
    )
    
    tools = [t["ferramenta"] for t in ctx.executed_tools]
    assert "consultar_condicoes_comerciais" in tools


def test_purchasing_agent_verifies_minimum_orders(test_context_with_offers):
    """Agente verifica pedidos mínimos dos fornecedores."""
    ctx, cycle_id = test_context_with_offers
    provider = DeterministicProvider()
    
    report = run_purchasing_agent(
        ctx,
        provider,
        "Verifique se os fornecedores atingem o pedido mínimo.",
    )
    
    tools = [t["ferramenta"] for t in ctx.executed_tools]
    assert "verificar_pedidos_minimos" in tools


def test_purchasing_agent_simulates_scenarios(test_context_with_offers):
    """Agente simula cenários de compra usando motor da Fase 1."""
    ctx, cycle_id = test_context_with_offers
    provider = DeterministicProvider()
    
    report = run_purchasing_agent(
        ctx,
        provider,
        "Simule cenários de compra considerando custo e prazo.",
    )
    
    tools = [t["ferramenta"] for t in ctx.executed_tools]
    assert "simular_cenarios" in tools
    
    assert report.cenario_recomendado["total"] == "235.00"
    assert report.alternativas


def test_purchasing_agent_validates_budget(test_context_with_offers):
    """Agente valida que a compra respeita o orçamento."""
    ctx, cycle_id = test_context_with_offers
    provider = DeterministicProvider()
    
    report = run_purchasing_agent(
        ctx,
        provider,
        "Valide se a compra está dentro do orçamento.",
        params={"orcamento_reais": "10000.00"},
    )
    
    tools = [t["ferramenta"] for t in ctx.executed_tools]
    assert "validar_orcamento" in tools


def test_purchasing_agent_redistributes_when_budget_exceeded(
    make_agent_context, make_purchase_cycle, publish_test_policy,
):
    """Agente redistribui compra quando orçamento é excedido."""
    publish_test_policy(orcamento_centavos=10_000, permitir_compra_parcial=True)
    cycle_id = make_purchase_cycle(orcamento="100.00", permitir_compra_parcial=True)
    ctx = make_agent_context("comprador", ciclo_id=cycle_id)
    provider = DeterministicProvider()
    
    report = run_purchasing_agent(
        ctx,
        provider,
        "Prepare compra com orçamento de R$ 100.",  # Orçamento baixo
        params={"orcamento_reais": "100.00"},
    )
    
    tools = [t["ferramenta"] for t in ctx.executed_tools]
    assert tools.index("validar_orcamento") < tools.index("redistribuir_compra")
    assert report.custo_total_conhecido_centavos == 10_000
    assert {item["sku"] for order in report.pedidos_por_fornecedor for item in order["itens"]} == {"A"}
    assert {row["sku"] for row in report.produtos_nao_atendidos} == {"B", "C"}


def test_purchasing_agent_does_not_create_drafts_over_explicit_budget(test_context_with_offers):
    ctx, _ = test_context_with_offers
    report = run_purchasing_agent(ctx, DeterministicProvider(), "Prepare uma proposta de até R$ 100.",
                                 params={"orcamento_reais": "100.00"})
    tools = {tool["ferramenta"] for tool in ctx.executed_tools}
    assert {"redistribuir_compra", "gerar_rascunho_pedido", "preparar_proposta"}.isdisjoint(tools)
    assert not report.pedidos_por_fornecedor
    assert any(row["tipo"] == "orcamento_insuficiente" for row in report.pendencias)


def test_purchasing_agent_identifies_negotiation_opportunities(test_context_with_offers):
    """Agente identifica oportunidades de negociação."""
    ctx, cycle_id = test_context_with_offers
    provider = DeterministicProvider()
    
    report = run_purchasing_agent(
        ctx,
        provider,
        "Identifique oportunidades de negociação com fornecedores.",
    )
    
    tools = [t["ferramenta"] for t in ctx.executed_tools]
    assert "identificar_oportunidades_negociacao" in tools


def test_purchasing_agent_prepares_negotiation_draft(test_context_with_offers):
    """Agente prepara rascunho de negociação (não envia)."""
    ctx, cycle_id = test_context_with_offers
    provider = DeterministicProvider()
    
    report = run_purchasing_agent(
        ctx,
        provider,
        "Prepare rascunhos de negociação para itens com preço elevado.",
    )
    
    tools = [t["ferramenta"] for t in ctx.executed_tools]
    assert tools.index("identificar_oportunidades_negociacao") < tools.index("preparar_negociacao")
    assert any(row["tipo"] == "preco_elevado" for row in report.pendencias)


def test_purchasing_agent_generates_order_drafts(test_context_with_offers):
    """Agente gera rascunhos de pedido por fornecedor."""
    ctx, cycle_id = test_context_with_offers
    provider = DeterministicProvider()
    
    report = run_purchasing_agent(
        ctx,
        provider,
        "Gere os rascunhos de pedido separados por fornecedor.",
    )
    
    tools = [t["ferramenta"] for t in ctx.executed_tools]
    assert "gerar_rascunho_pedido" in tools
    
    assert [row["subtotal"] for row in report.pedidos_por_fornecedor] == ["235.00"]
    assert all(row["status"] == "rascunho_aguardando_aprovacao" for row in report.pedidos_por_fornecedor)


def test_purchasing_agent_prepares_proposal(test_context_with_offers):
    """Agente prepara proposta para aprovação humana."""
    ctx, cycle_id = test_context_with_offers
    provider = DeterministicProvider()
    
    report = run_purchasing_agent(
        ctx,
        provider,
        "Prepare a proposta final para aprovação.",
    )
    
    tools = [t["ferramenta"] for t in ctx.executed_tools]
    assert "preparar_proposta" in tools


def test_purchasing_agent_reports_known_costs(test_context_with_offers):
    """Agente reporta custos conhecidos separadamente de custos pendentes."""
    ctx, cycle_id = test_context_with_offers
    provider = DeterministicProvider()
    
    report = run_purchasing_agent(
        ctx,
        provider,
        "Informe o custo total conhecido e custos pendentes.",
    )
    
    assert report.custo_total_conhecido_centavos == 23_500
    assert not report.custos_pendentes


def test_purchasing_agent_reports_served_and_missing_products(test_context_with_offers):
    """Agente reporta produtos atendidos e não atendidos."""
    ctx, cycle_id = test_context_with_offers
    provider = DeterministicProvider()
    
    report = run_purchasing_agent(
        ctx,
        provider,
        "Informe quantos produtos foram atendidos e quantos ficaram pendentes.",
    )
    
    assert report.produtos_atendidos == 2
    assert [(r["sku"], r["quantidade"]) for r in report.produtos_nao_atendidos] == [("C", 3)]


def test_purchasing_agent_requires_approval_for_proposal(test_context_with_offers):
    """Agente registra que proposta aguarda aprovação humana."""
    ctx, cycle_id = test_context_with_offers
    provider = DeterministicProvider()
    
    report = run_purchasing_agent(
        ctx,
        provider,
        "Prepare proposta e aguarde aprovação do comprador.",
    )
    
    decision, = report.decisoes_aguardando_aprovacao
    assert decision["tipo"] == "aprovar_proposta"
    assert decision["proposta_id"]
    with ctx.db.transaction() as session:
        cycle = get_cycle(session, cycle_id)
        replenishment = session.get(Replenishment, cycle.reposicao_id)
        assert replenishment.status == "proposta_pronta"


def test_purchasing_agent_returns_error_when_no_cycle(test_context_with_offers):
    """Agente informa que precisa de ciclo quando não há um."""
    ctx, _ = test_context_with_offers
    ctx.ciclo_id = None  # Remover ciclo
    
    provider = DeterministicProvider()
    
    report = run_purchasing_agent(
        ctx,
        provider,
        "Prepare uma proposta de compra.",
    )
    
    # Deve informar ausência de ciclo
    assert report.ciclo_id is None
    just_text = report.justificativa_comercial.lower()
    assert "ciclo" in just_text or "nenhum" in just_text


def test_purchasing_agent_returns_error_when_no_eligible_offers(make_agent_context, make_purchase_cycle):
    """Agente informa quando não há ofertas elegíveis."""
    ctx = make_agent_context("comprador", ciclo_id=make_purchase_cycle(with_offers=False))
    provider = DeterministicProvider()
    
    # Em contexto sem ofertas importadas, não haverá ofertas elegíveis
    report = run_purchasing_agent(
        ctx,
        provider,
        "Simule cenários com as ofertas disponíveis.",
    )
    
    tools = [t["ferramenta"] for t in ctx.executed_tools]
    assert tools == ["consultar_ofertas_elegiveis"]
    assert not report.cenario_recomendado
    assert [row["tipo"] for row in report.pendencias] == ["sem_ofertas_elegiveis"]


def test_purchasing_agent_respects_permission_to_simulate(test_context_with_offers):
    """Agente respeita permissão para simular proposta."""
    ctx, cycle_id = test_context_with_offers
    ctx.policy.permissoes_agentes.comprador_simular_proposta = False
    
    provider = DeterministicProvider()
    
    report = run_purchasing_agent(
        ctx,
        provider,
        "Simule cenários de compra.",
    )
    
    # Não deve ter simulado se permissão desabilitada
    tools = [t["ferramenta"] for t in ctx.executed_tools]
    assert {"simular_cenarios", "validar_orcamento", "gerar_rascunho_pedido", "preparar_proposta"}.isdisjoint(tools)
    assert any(row["tipo"] == "simulacao_proposta_desabilitada" for row in report.pendencias)


def test_purchasing_agent_records_evidences(test_context_with_offers):
    """Agente registra evidências consultadas."""
    ctx, cycle_id = test_context_with_offers
    provider = DeterministicProvider()
    
    report = run_purchasing_agent(
        ctx,
        provider,
        "Prepare proposta e documente evidências.",
    )
    
    assert len(ctx.evidences) > 0
    assert len(report.evidencias) > 0
