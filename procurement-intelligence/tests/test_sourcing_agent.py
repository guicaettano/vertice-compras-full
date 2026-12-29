"""Testes do Agente de Cotação: fornecedores, ofertas, identidade e lacunas."""
import pytest

from app.agents.runtime import DeterministicProvider
from app.agents.sourcing_agent import run_sourcing_agent
from tests.conftest import SUPPLIER_A, SUPPLIER_B


@pytest.fixture
def test_context_with_cycle(make_agent_context, make_purchase_cycle, publish_test_policy):
    publish_test_policy()
    cycle_id = make_purchase_cycle()
    return make_agent_context("cotacao", ciclo_id=cycle_id), cycle_id


def test_sourcing_agent_lists_suppliers_first(test_context_with_cycle):
    """Agente de Cotação lista fornecedores como primeira ação."""
    ctx, cycle_id = test_context_with_cycle
    provider = DeterministicProvider()
    
    report = run_sourcing_agent(
        ctx,
        provider,
        "Liste os fornecedores disponíveis.",
    )
    
    tools = [t["ferramenta"] for t in ctx.executed_tools]
    assert "listar_fornecedores" in tools
    assert tools.index("listar_fornecedores") == 0


def test_sourcing_agent_consults_purchase_list(test_context_with_cycle):
    """Agente consulta a lista de compra do ciclo."""
    ctx, cycle_id = test_context_with_cycle
    provider = DeterministicProvider()
    
    report = run_sourcing_agent(
        ctx,
        provider,
        "Consulte a lista de compra e identifique o que precisa cotar.",
    )
    
    tools = [t["ferramenta"] for t in ctx.executed_tools]
    assert "consultar_lista_compra" in tools
    
    assert report.ciclo_id == cycle_id


def test_sourcing_agent_looks_up_supplier_codes(test_context_with_cycle):
    """Agente localiza códigos dos fornecedores para os SKUs."""
    ctx, cycle_id = test_context_with_cycle
    provider = DeterministicProvider()
    
    report = run_sourcing_agent(
        ctx,
        provider,
        "Localize os códigos dos fornecedores para os produtos da lista.",
    )
    
    tools = [t["ferramenta"] for t in ctx.executed_tools]
    assert "localizar_codigos_fornecedor" in tools


def test_sourcing_agent_checks_existing_offers(test_context_with_cycle):
    """Agente verifica ofertas já importadas no ciclo."""
    ctx, cycle_id = test_context_with_cycle
    provider = DeterministicProvider()
    
    report = run_sourcing_agent(
        ctx,
        provider,
        "Verifique quais ofertas já foram importadas.",
    )
    
    tools = [t["ferramenta"] for t in ctx.executed_tools]
    assert "consultar_ofertas_existentes" in tools
    
    assert {row["sku"] for row in report.ofertas_elegiveis} == {"A", "B"}
    assert [row["sku"] for row in report.ofertas_em_revisao] == ["C"]
    assert report.ofertas_em_revisao[0]["fonte_id"]


def test_sourcing_agent_identifies_missing_offers(test_context_with_cycle):
    """Agente identifica produtos sem oferta."""
    ctx, cycle_id = test_context_with_cycle
    provider = DeterministicProvider()
    
    report = run_sourcing_agent(
        ctx,
        provider,
        "Identifique quais produtos ainda não têm oferta.",
    )
    
    tools = [t["ferramenta"] for t in ctx.executed_tools]
    assert "identificar_ofertas_ausentes" in tools
    
    assert report.itens_sem_oferta == ["C"]
    assert report.itens_oferta_unica == ["B"]


def test_sourcing_agent_prepares_rfq_draft_for_missing_items(test_context_with_cycle):
    """Agente prepara rascunhos de solicitação para itens sem oferta."""
    ctx, cycle_id = test_context_with_cycle
    provider = DeterministicProvider()
    
    report = run_sourcing_agent(
        ctx,
        provider,
        "Prepare solicitações de cotação para os itens sem oferta.",
    )
    
    tools = [t["ferramenta"] for t in ctx.executed_tools]
    assert tools.index("identificar_ofertas_ausentes") < tools.index("preparar_solicitacao_cotacao")
    assert {row["fornecedor_cnpj"] for row in report.rascunhos_solicitacao} == {SUPPLIER_A, SUPPLIER_B}
    assert all(not row["envio_automatico"] for row in report.rascunhos_solicitacao)
    assert all("C" in {item["sku"] for item in row["itens"]} for row in report.rascunhos_solicitacao)


def test_sourcing_agent_next_actions_suggest_requesting_quotes(test_context_with_cycle):
    """Agente sugere solicitar cotações quando há itens sem oferta."""
    ctx, cycle_id = test_context_with_cycle
    provider = DeterministicProvider()
    
    report = run_sourcing_agent(
        ctx,
        provider,
        "Analise a cobertura de ofertas e sugira próximas ações.",
    )
    
    assert report.itens_sem_oferta == ["C"]
    assert any("Solicitar cotações" in action for action in report.proximas_acoes)


def test_sourcing_agent_next_actions_suggest_review_when_pending(test_context_with_cycle):
    """Agente sugere revisar ofertas pendentes na Central de Decisões."""
    ctx, cycle_id = test_context_with_cycle
    provider = DeterministicProvider()
    
    report = run_sourcing_agent(
        ctx,
        provider,
        "Verifique se há ofertas pendentes de revisão.",
    )
    
    assert [row["sku"] for row in report.ofertas_em_revisao] == ["C"]
    assert any("Central de Decisões" in action for action in report.proximas_acoes)


def test_sourcing_agent_next_actions_suggest_purchasing_when_eligible(test_context_with_cycle):
    """Agente sugere Comprador quando há ofertas elegíveis."""
    ctx, cycle_id = test_context_with_cycle
    provider = DeterministicProvider()
    
    report = run_sourcing_agent(
        ctx,
        provider,
        "Verifique se há ofertas prontas para compra.",
    )
    
    assert report.ofertas_elegiveis
    assert any("Agente Comprador" in action for action in report.proximas_acoes)


def test_sourcing_agent_returns_error_when_no_cycle(test_context_with_cycle):
    """Agente informa que precisa de ciclo quando não há um."""
    ctx, _ = test_context_with_cycle
    ctx.ciclo_id = None  # Remover ciclo
    
    provider = DeterministicProvider()
    
    report = run_sourcing_agent(
        ctx,
        provider,
        "Busque ofertas.",
    )
    
    # Deve informar ausência de ciclo
    assert report.ciclo_id is None
    assert [row["tipo"] for row in report.pendencias] == ["sem_ciclo"]


def test_sourcing_agent_respects_permission_to_prepare_rfq(test_context_with_cycle):
    """Agente respeita permissão para preparar solicitação de cotação."""
    ctx, cycle_id = test_context_with_cycle
    ctx.policy.permissoes_agentes.cotacao_preparar_solicitacao = False
    
    provider = DeterministicProvider()
    
    report = run_sourcing_agent(
        ctx,
        provider,
        "Prepare solicitações de cotação.",
    )
    
    # Não deve ter preparado RFQ se permissão desabilitada
    tools = [t["ferramenta"] for t in ctx.executed_tools]
    assert "preparar_solicitacao_cotacao" not in tools
    assert not report.rascunhos_solicitacao
    assert any(row["tipo"] == "preparacao_cotacao_desabilitada" for row in report.pendencias)


def test_sourcing_agent_records_supplier_information(test_context_with_cycle):
    """Agente registra informações dos fornecedores consultados."""
    ctx, cycle_id = test_context_with_cycle
    provider = DeterministicProvider()
    
    report = run_sourcing_agent(
        ctx,
        provider,
        "Liste e documente os fornecedores disponíveis.",
    )
    
    assert {row["cnpj"]: row["nome"] for row in report.fornecedores_consultados} == {
        SUPPLIER_A: "Fornecedor A", SUPPLIER_B: "Fornecedor B",
    }


def test_sourcing_agent_handles_portal_consultation_parameter(test_context_with_cycle):
    """Agente consulta portal quando parâmetro indica."""
    ctx, cycle_id = test_context_with_cycle
    provider = DeterministicProvider()
    
    report = run_sourcing_agent(
        ctx,
        provider,
        "Consulte o portal autorizado para itens sem oferta.",
        params={"consultar_portal": True},
    )
    
    tools = [t["ferramenta"] for t in ctx.executed_tools]
    assert tools.index("identificar_ofertas_ausentes") < tools.index("consultar_portal_autorizado")
    assert any(row["tipo"] == "conector_indisponivel" for row in report.pendencias)


def test_sourcing_agent_records_evidences(test_context_with_cycle):
    """Agente registra evidências consultadas."""
    ctx, cycle_id = test_context_with_cycle
    provider = DeterministicProvider()
    
    report = run_sourcing_agent(
        ctx,
        provider,
        "Analise ofertas e documente evidências.",
    )
    
    assert len(ctx.evidences) > 0
    assert len(report.evidencias) > 0
