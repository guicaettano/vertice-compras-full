import pytest

from app.agents.coordinator import ObjectiveClarification, execute_agent, parse_objective
from app.config import Settings


@pytest.mark.parametrize(("phrase", "expected"), [
    ("R$ 20.000,00", "20000.00"), ("R$ 20.000", "20000.00"),
    ("R$ 20000", "20000.00"), ("R$ 20 mil", "20000.00"),
    ("R$ 1.500,50", "1500.50"), ("R$ 1.500", "1500.00"),
    ("R$ 500,90", "500.90"), ("15 mil reais", "15000.00"),
    ("orçamento de 30 mil", "30000.00"), ("R$ 2,5 mil", "2500.00"),
    ("R$ 100.000,00", "100000.00"),
])
def test_brazilian_budgets(phrase, expected):
    store, params, issues = parse_objective(f"Prepare uma compra para a CCI com {phrase}.")
    assert (store, params["orcamento_reais"], issues) == ("rr-motos", expected, [])


@pytest.mark.parametrize("phrase", [
    "R$ -200", "R$ quinhentos", "R$ 1,500.50", "R$ 1.000.000.000.000",
    "R$ 1..500", "R$ 200 ou R$ 400", "R$ 5 milhões",
])
def test_invalid_or_ambiguous_budget(phrase):
    _, params, issues = parse_objective(f"Prepare uma compra para a CCI com {phrase}.")
    assert "orcamento_reais" not in params
    assert issues


def test_preferred_spend_with_higher_available_budget():
    _, params, issues = parse_objective(
        "Tenho R$ 20 mil disponíveis, mas gostaria de gastar apenas R$ 15 mil nesta compra.",
        "rr-motos",
    )
    assert params["orcamento_reais"] == "15000.00"
    assert not issues


@pytest.mark.parametrize(("text", "store"), [
    ("Prepare uma compra para a R&R Motos.", "rr-motos"),
    ("Analise o estoque da TagPlus.", "rr-autopecas"),
    ("Analise o estoque da CCI.", "rr-motos"),
])
def test_store_aliases(text, store):
    resolved, _, issues = parse_objective(text)
    assert resolved == store
    assert not issues


@pytest.mark.parametrize("objective", [
    "Prepare uma compra de R$ 10 mil.",
    "Analise as duas lojas.",
])
def test_ambiguous_store_stops_before_database_access(objective):
    with pytest.raises(ObjectiveClarification):
        execute_agent(None, Settings(), agente_id="coordenador", objetivo=objective)


def test_explicit_store_and_structured_values_preserved_on_conflict():
    store, params, issues = parse_objective(
        "Analise a CCI para os próximos 30 dias com orçamento de R$ 2.000,00.",
        "rr-autopecas",
        {"orcamento_reais": "1000.00", "horizonte_dias": 15},
    )
    assert store == "rr-autopecas"
    assert params["orcamento_reais"] == "1000.00"
    assert params["horizonte_dias"] == 15
    assert len(issues) == 3


def test_extracts_parameters_with_separate_day_roles():
    _, params, issues = parse_objective(
        "Analise a CCI para os próximos 45 dias, vendas dos últimos 90 dias, "
        "estoque de segurança de 8 dias, priorize produtos em ruptura e não aceite "
        "atendimento parcial. Categorias: freios, filtros. Marcas: Bosch. "
        "Fornecedores preferenciais: A, B."
    )
    assert not issues
    assert params["horizonte_dias"] == 45
    assert params["janela_vendas_dias"] == 90
    assert params["estoque_seguranca_dias"] == 8
    assert params["priorizar_ruptura"] is True
    assert params["permitir_compra_parcial"] is False
    assert params["categorias"] == ["freios", "filtros"]
    assert params["marcas"] == ["Bosch"]
    assert params["fornecedores_preferenciais"] == ["A", "B"]


def test_context_store_is_used_only_when_consistent():
    store, _, issues = parse_objective("Compare as ofertas disponíveis.", context_store="rr-autopecas")
    assert store == "rr-autopecas"
    assert not issues
    assert parse_objective("Analise a CCI.", context_store="rr-autopecas")[2]
