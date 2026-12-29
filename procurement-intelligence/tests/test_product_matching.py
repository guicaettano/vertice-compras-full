from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.config import ProductMatchPolicy, Settings
from app.main import create_app
from app.matching.product_engine import assess_product
from app.matching.product_evaluation import evaluate
from app.matching.product_normalization import normalize_product
from app.matching.product_schemas import Decision, MatchType, ProductInput
from examples.seed import migrate, sample_pdfs


def product(**attributes):
    return normalize_product(ProductInput(**({
        "supplier_id": "supplier", "supplier_sku": "sku", "description": "Retentor de bengala", "unit": "UN",
    } | attributes)))


@pytest.mark.parametrize(("a", "b", "expected", "decision"), [
    ({"ean": "7891234567890"}, {"ean": "7891234567890"}, MatchType.EXACT_MATCH, Decision.AUTO_APPROVED),
    ({"ean": "7891234567890", "packaging": "avulso", "units_per_package": 1},
     {"ean": "7891234567890"}, MatchType.EXACT_MATCH, Decision.AUTO_APPROVED),
    ({"manufacturer": "Corteco", "manufacturer_code": "0320-CP"},
     {"manufacturer": "CORTECO", "manufacturer_code": "0320CP", "description": "RET de bengala"},
     MatchType.EXACT_MATCH, Decision.AUTO_APPROVED),
    ({"ean": "7891234567890", "technical_attributes": {"side": "left"}},
     {"ean": "7891234567890", "technical_attributes": {"side": "right"}}, MatchType.NOT_MATCH, Decision.BLOCKED),
    ({"ean": "7891234567890", "description": "Retentor bengala Honda CG 150 2004-2008"},
     {"ean": "7891234567890", "description": "Retentor bengala Honda CG 160 2018-2022"},
     MatchType.NOT_MATCH, Decision.BLOCKED),
    ({"description": "Componente", "unit": None},
     {"description": "Carenagem", "unit": None}, MatchType.UNKNOWN, Decision.NOT_APPROVED),
    ({}, {"supplier_id": "other"}, MatchType.SIMILAR, Decision.NOT_APPROVED),
    ({"ean": "7891234567890", "packaging": "caixa", "units_per_package": 10},
     {"ean": "7891234567890"}, MatchType.EXACT_MATCH, Decision.BLOCKED),
    ({"ean": "7891234567890", "description": "Coroa 48 dentes Titan 125"},
     {"ean": "7891234567890", "description": "Coroa 45D Titan 125"}, MatchType.NOT_MATCH, Decision.BLOCKED),
])
def test_product_policy(a, b, expected, decision):
    result = assess_product(product(**a), product(**b), ProductMatchPolicy())
    assert (result.match_type, result.decision) == (expected, decision)


def test_thresholds_do_not_override_conflicts():
    policy = ProductMatchPolicy(automatic_threshold=85, review_threshold=75, manufacturer_code_weight=89)
    identity = {"manufacturer": "Corteco", "manufacturer_code": "X01"}
    assert assess_product(product(**identity), product(**identity), policy).decision == Decision.AUTO_APPROVED
    wrong = identity | {"technical_attributes": {"side": "right"}}
    left = identity | {"technical_attributes": {"side": "left"}}
    assert assess_product(product(**left), product(**wrong), policy).decision == Decision.BLOCKED
    assert assess_product(product(**identity), product(**identity), ProductMatchPolicy()).confidence_score == 98


def test_material_synonyms_record_original_and_rule():
    identity = {"manufacturer": "Marca A", "manufacturer_code": "A1"}
    left = product(**identity, technical_attributes={"Material": "Inox"})
    right = product(**identity, technical_attributes={"Material": "Aço inoxidável"})
    result = assess_product(left, right, ProductMatchPolicy())
    assert result.decision == Decision.AUTO_APPROVED
    assert result.matching_evidence["attribute_normalization"]["b"] == [{
        "attribute": "material", "source_field": "Material", "original": "Aço inoxidável",
        "canonical": "inox", "source": "technical_attributes", "rule": "default_synonym",
    }]


@pytest.mark.parametrize(("a", "b"), [("aço", "inox"), ("inox", "nylon"),
                                       ("inox 304", "inox 316"), ("inox", "inox 304")])
def test_material_specificity_is_preserved(a, b):
    identity = {"manufacturer": "Marca A", "manufacturer_code": "A1"}
    left = product(**identity, technical_attributes={"material": a})
    right = product(**identity, technical_attributes={"material": b})
    result = assess_product(left, right, ProductMatchPolicy())
    assert result.decision == Decision.BLOCKED
    assert {conflict["field"] for conflict in result.conflicts} == {"material"}


def test_material_synonym_configuration_rejects_cross_material_alias(monkeypatch):
    monkeypatch.setenv("PROCUREMENT_PRODUCT_ATTRIBUTE_SYNONYMS", '{"material":{"nylon":"inox"}}')
    with pytest.raises(ValueError, match="Sinônimo fora"):
        Settings.from_env()


def test_configured_material_synonym_in_api(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("PROCUREMENT_PRODUCT_ATTRIBUTE_SYNONYMS", '{"material":{"stainless steel":"inox"}}')
    settings = Settings.from_env().model_copy(update={"data_dir": tmp_path, "database_url": None})
    migrate(settings)
    with TestClient(create_app(settings)) as client:
        suppliers = [client.post("/fornecedores", json={"nome": name}).raise_for_status().json()["id"]
                     for name in ("A", "B")]
        ids = []
        for supplier_id, material in zip(suppliers, ("Stainless Steel", "inox"), strict=True):
            response = client.post("/products", json={
                "supplier_id": supplier_id, "supplier_sku": "001", "unit": "UN", "description": "Retentor",
                "manufacturer": "Marca", "manufacturer_code": "R01", "technical_attributes": {"material": material},
            }).raise_for_status().json()
            assert response["technical_attributes"] == {"material": material}
            ids.append(response["id"])
        fields = {"product_a_id": ids[0], "product_b_id": ids[1]}
        result = client.post("/matching/compare", json=fields).raise_for_status().json()
        assert result["decision"] == "AUTO_APPROVED"
        saved = client.get(f'/matching/{result["id"]}').raise_for_status().json()
        evidence = saved["matching_evidence"]["attribute_normalization"]
        entry, = [row for rows in evidence.values() for row in rows if row["original"] == "Stainless Steel"]
        assert (entry["canonical"], entry["rule"]) == ("inox", "configured_synonym")


def test_metrics():
    result = evaluate([
        (Decision.AUTO_APPROVED, MatchType.EXACT_MATCH, "retentor"),
        (Decision.AUTO_APPROVED, MatchType.NOT_MATCH, "retentor"),
        (Decision.HUMAN_REVIEW, MatchType.EQUIVALENT, "rolamento"),
        (Decision.BLOCKED, MatchType.NOT_MATCH, "rolamento"),
        (Decision.NOT_APPROVED, None, "rolamento"),
    ])
    assert result.precision == result.recall == result.f1_score == result.false_positive_rate == 0.5
    assert result.automatic_match_coverage == 0.4
    assert result.labeled_pairs == 4
    assert result.accuracy_by_category["retentor"].accuracy == 0.5
    assert evaluate([]).precision is None


def test_catalog_api(tmp_path: Path):
    settings = Settings(data_dir=tmp_path)
    migrate(settings)
    with TestClient(create_app(settings)) as client:
        def post(path, value):
            return client.post(path, json=value).raise_for_status().json()

        suppliers = [post("/fornecedores", {"nome": name})["id"] for name in ("CCI A", "TagPlus B")]
        base = {
            "supplier_id": suppliers[0], "supplier_sku": "001", "unit": "UN", "description": "Patim de freio",
            "manufacturer": "Marca A", "manufacturer_code": "AB-12", "alternate_codes": ["AB-13"],
            "category": "Freios", "technical_attributes": {"position": "front", "diameter": "110 mm"},
        }
        a = post("/products", base)
        assert post("/products", base)["id"] == a["id"]
        assert client.post("/products", json=base | {"unit": "CX"}).status_code == 409
        b = post("/products", base | {
            "supplier_id": suppliers[1], "manufacturer": "Marca B", "manufacturer_code": "BX12",
            "alternate_codes": [], "cross_references": [{"manufacturer": "Marca A", "code": "AB13"}],
        })
        same_supplier = post("/products", base | {"supplier_sku": "002"})
        comparison = {"product_a_id": a["id"], "product_b_id": b["id"]}
        found = post("/matching/search", {"product_id": b["id"]})
        assert {item["product_b_id"] for item in found} == {a["id"], same_supplier["id"]}
        assert [item["product_b_id"] for item in post("/matching/search", {"product_id": a["id"]})] == [b["id"]]
        match = post("/matching/compare", comparison)
        assert match["match_type"] == "SIMILAR" and match["decision"] == "HUMAN_REVIEW"
        assert match["matching_evidence"]["cross_reference"]
        reversed_ids = dict(zip(comparison, reversed(comparison.values()), strict=True))
        assert post("/matching/compare", reversed_ids)["id"] == match["id"]
        route = f'/matching/{match["id"]}'
        feedback = {"reviewer": "comprador", "reason": "Fabricantes confirmaram a substituição."}
        assert post(route + "/review", feedback | {"match_type": "SIMILAR"})["decision"] == "HUMAN_SIMILAR"
        assert post(route + "/review", feedback | {"match_type": "EQUIVALENT"})["decision"] == "HUMAN_CONFIRMED"
        assert post("/matching/compare", comparison)["match_type"] == "EQUIVALENT"
        assert post("/matching/search", {"product_id": b["id"]})[0]["match_type"] == "EQUIVALENT"
        assert client.get(route).raise_for_status().json()["review"]["reason"] == feedback["reason"]
        negative = post("/products", base | {"supplier_id": suppliers[1], "supplier_sku": "003",
                                             "technical_attributes": {"position": "rear"}})
        blocked = post("/matching/compare", comparison | {"product_b_id": negative["id"]})
        assert blocked["decision"] == "BLOCKED"
        review_url = f'/matching/{blocked["id"]}/review'
        assert client.post(review_url, json=feedback | {"match_type": "EQUIVALENT"}).status_code == 409
        assert post(review_url, feedback | {"match_type": "NOT_MATCH"})["decision"] == "HUMAN_REJECTED"
        metrics = client.get("/matching/metrics").raise_for_status().json()
        assert metrics["true_negatives"] == metrics["false_negatives"] == 1
        assert metrics["recall"] == 0 and metrics["automatic_match_coverage"] == 0

        lot = client.post("/cotacoes/upload", files=sample_pdfs()).raise_for_status().json()["id"]
        items = client.get(f"/cotacoes/{lot}/itens").raise_for_status().json()
        imported = post("/products", {"quote_item_id": items[0]["id"]})
        assert imported["description"] == items[0]["dados"]["original"]["descricao"]
