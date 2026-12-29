"""Conferência de alternativas de peças sem vincular identidades."""
import pytest

from app.matching.application_matcher import application_alternatives, fitments


def offer(key: str, supplier: str, description: str, application: str) -> dict[str, object]:
    return {
        "item_id": key, "fornecedor_id": supplier, "descricao_original": description,
        "aplicacao": application, "item_canonico": None, "marca": supplier,
        "referencia": key, "especificacoes": {}, "embalagem": "avulso", "unidade": "unidade", "quantidade": 1,
    }


def test_overlap_for_bros_with_version_unspecified_on_one_side() -> None:
    a = offer("MMCB049", "Mide Parts", "CABO VELOCIMETRO", "HONDA NXR 150 BROS\n2006-2010")
    b = offer("9020830145", "Controlflex", "Cabo do Velocímetro", "Honda / Nxr 150 Bros Esd 06-14")
    pair, = application_alternatives([a, b])
    assert pair["veiculo"] == "Honda NXR 150 Bros"
    assert (pair["ano_inicio"], pair["ano_fim"]) == (2006, 2010)
    assert pair["versoes_a"] == ()
    assert pair["versoes_b"] == ("esd",)
    assert len(pair["observacoes"]) == 2


@pytest.mark.parametrize(("description", "application"), [
    ("Cabo do Velocímetro", "Honda NXR 150 Bros 2011–2014"),
    ("Cabo do Velocímetro", "Honda NXR 160 Bros 2006–2010"),
    ("Cabo de embreagem", "Honda NXR 150 Bros 2006–2010"),
    ("Cabo do Velocímetro", "Honda NXR 150 Bros ES 2006–2010"),
    ("Cabo do Velocímetro", "Honda NXR 150 Bros"),
])
def test_excludes_incompatible_or_unspecified_application(description: str, application: str) -> None:
    a = offer("A", "Loja A", "Cabo Veloc", "Honda NXR 150 Bros ESD 2006–2010")
    b = offer("B", "Loja B", description, application)
    assert application_alternatives([a, b]) == []


def test_respects_explicit_part_position() -> None:
    application = "Honda CG 150 Titan 2006–2010"
    a = offer("A", "Loja A", "Pastilha de freio dianteira", application) | {"especificacoes": {"lado": "dianteiro"}}
    b = offer("B", "Loja B", "Pastilha de freio traseira", application) | {"especificacoes": {"lado": "traseiro"}}
    assert application_alternatives([a, b]) == []


def test_multiple_applications_keep_their_own_ranges() -> None:
    parsed = fitments("Honda CG 125 FAN 2005–2015 POP 110i 2015–2018 SHINERAY CG 125 2010–2012")
    assert [(row.vehicle, row.start, row.end, row.versions) for row in parsed] == [
        ("Honda CG 125", 2005, 2015, ("fan",)),
        ("Honda POP 110", 2015, 2018, ("i",)),
    ]

