"""Política de decisão aplicada a variantes e conflitos de produto."""
import pytest

from app.matching.candidate_generator import candidates
from app.matching.matcher_orchestrator import AUTO, REVIEW, assess
from app.models.schemas import ItemData, RawItem
from app.normalization.attribute_extractor import extract_attributes


def item(name: str, **fields: str) -> ItemData:
    return extract_attributes(RawItem(descricao=name, unidade="UN", page=1, row=1, **fields))


def test_identical() -> None:
    assert assess(item("Cafeteira 220V"), item("cafeteira 220 v"))["status"] == AUTO


def test_exact_reference_with_different_names() -> None:
    a = item("Ferramenta de aperto", referencia="FX12", marca="Terra")
    b = item("Chave sextavada", referencia="FX12", marca="Terra")
    assert list(candidates([("a", "1", a), ("b", "2", b)], 70, 20)) == [("a", "b")]
    assert assess(a, b)["status"] == AUTO


@pytest.mark.parametrize(("left", "right"), [
    ("Cimento CP-II 50kg", "CIMENTO CP II E 32 SACO 50 KG"),
    ("Parafuso sextavado 1/2 polegada", "Parafuso sextavado 1/2 pol inox"),
    ("Cabo flexível 2,5mm 100m", "Cabo flexível 2,5 mm rolo 100 metros"),
    ("Tinta acrílica branca 18L", "Tinta acrílica branca 3,6L"),
    ("Luva nitrílica tamanho G", "Luva nitrílica tamanho M"),
    ("Cafeteira 220V", "Cafeteira 127V"),
])
def test_ambiguity_and_technical_conflicts(left: str, right: str) -> None:
    assert assess(item(left, marca="Igual"), item(right, marca="Igual"))["status"] == REVIEW


def test_same_name_different_packaging() -> None:
    a = item("Prego comum", embalagem="caixa", conteudo="12")
    b = item("Prego comum", embalagem="pacote", conteudo="12")
    outcome = assess(a, b)
    assert outcome["status"] == REVIEW
    assert outcome["evidencias"]["divergencias"]["embalagem"]["tipo"] == "conflito"


def test_reference_formatting_preserves_original_and_respects_packaging() -> None:
    a = item("Patim de freio dianteiro", marca="Cobreq", referencia="0320-CP")
    b = item("Sapata de freio dianteira", marca="COBREQ", referencia="0320CP")
    outcome = assess(a, b)
    assert outcome["status"] == AUTO
    assert outcome["evidencias"]["identificadores"] == ["referencia"]
    assert outcome["evidencias"]["a"]["original"]["referencia"] == "0320-CP"
    pack = item("Sapata de freio dianteira", marca="Cobreq", referencia="0320CP", embalagem="caixa", conteudo="2")
    assert assess(a, pack)["status"] == REVIEW


@pytest.mark.parametrize(("ref_a", "ref_b", "brand_b"), [
    ("0320-CP", "0320CP", "Diafrag"),
    ("0320-CPX", "0320CP", "Cobreq"),
    ("03-20CP", "0320CP", "Cobreq"),
    ("03/20CP", "0320CP", "Cobreq"),
])
def test_reference_variants_preserve_meaningful_differences(ref_a: str, ref_b: str, brand_b: str) -> None:
    a = item("Patim de freio dianteiro", marca="Cobreq", referencia=ref_a)
    b = item("Patim de freio dianteiro", marca=brand_b, referencia=ref_b)
    outcome = assess(a, b)
    assert outcome["status"] == REVIEW
    assert not outcome["evidencias"]["identificadores"]
    assert outcome["evidencias"]["divergencias"]["referencia"]["tipo"] == "conflito"


def test_sprocket_without_reference_is_retrieved_for_review() -> None:
    a = item("Coroa de transmissão 48 dentes Titan 125", marca="Scud", referencia="SC-T125-48")
    b = item("TITAN 125 - ENGRENAGEM TRASEIRA 48D", marca="SCUD")
    other = item("TITAN 125 - ENGRENAGEM TRASEIRA 45D", marca="SCUD")
    assert list(candidates([("a", "1", a), ("b", "2", b), ("c", "2", other)], 100, 1)) == [("a", "b")]
    outcome = assess(a, b)
    assert outcome["status"] == REVIEW
    assert outcome["evidencias"]["coroa_compativel"] == ("scud", "titan", "125", "48")
    assert not assess(a, other)["evidencias"]["coroa_compativel"]

