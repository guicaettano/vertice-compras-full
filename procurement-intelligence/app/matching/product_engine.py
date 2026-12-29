"""Combina sinais de identidade e compatibilidade para decisões auditáveis."""
from dataclasses import asdict

from app.config import ProductMatchPolicy
from app.matching.feature_builder import features
from app.matching.ml_matcher import MLMatcher
from app.matching.product_normalization import NormalizedProduct
from app.matching.product_schemas import Decision, MatchAssessment, MatchType, VehicleApplication
from app.matching.rule_matcher import matching_codes, same_reference

COMMERCIAL = ("unidade_padronizada", "embalagem", "quantidade_por_embalagem")


def shared_references(left: frozenset[tuple[str, str]], right: frozenset[tuple[str, str]]) -> bool:
    return any(maker_a == maker_b and matching_codes(code_a, code_b)
               for maker_a, code_a in left for maker_b, code_b in right)


def vehicle_overlap(left: tuple[VehicleApplication, ...], right: tuple[VehicleApplication, ...]) -> list[dict]:
    overlaps = []
    for a in left:
        for b in right:
            start, end = max(a.year_from, b.year_from), min(a.year_to, b.year_to)
            if (a.make, a.model) == (b.make, b.model) and start <= end and (
                not a.version or not b.version or a.version == b.version
            ):
                overlaps.append({
                    "make": a.make, "model": a.model, "year_from": start, "year_to": end,
                    "version_a": a.version, "version_b": b.version,
                })
    return overlaps


def assess_product(a: NormalizedProduct, b: NormalizedProduct, policy: ProductMatchPolicy,
                   cosine: float | None = None, classifier: MLMatcher | None = None) -> MatchAssessment:
    left, right = a.item, b.item
    vector = features(left, right, cosine)
    lexical = float(vector["score_wratio"] or 0) / 100
    same_ean = bool(left.ean_gtin and left.ean_gtin == right.ean_gtin)
    same_maker = bool(left.marca and left.marca == right.marca)
    same_code = same_reference(left, right)
    alternate_code = not same_code and shared_references(a.codes, b.codes)
    cross_reference = (shared_references(a.cross_references, b.codes)
                       or shared_references(b.cross_references, a.codes)
                       or shared_references(a.cross_references, b.cross_references))
    strong_identity = same_ean or same_code
    overlaps = vehicle_overlap(a.vehicles, b.vehicles)
    same_fitment = bool(overlaps) and all(
        any(item == other for other in b.vehicles) for item in a.vehicles
    ) and all(any(item == other for other in a.vehicles) for item in b.vehicles)

    conflicts: list[dict] = []
    missing: list[str] = []
    shared_attributes: list[str] = []
    attributes = left.especificacoes.keys() | right.especificacoes.keys()

    def check(field: str, value_a: object, value_b: object, kind: str) -> None:
        if value_a is None or value_b is None:
            missing.append(field)
        elif value_a != value_b:
            conflicts.append({"field": field, "a": value_a, "b": value_b, "kind": kind, "critical": True})

    for field in sorted(attributes):
        value_a, value_b = left.especificacoes.get(field), right.especificacoes.get(field)
        check(field, value_a, value_b, "technical")
        if value_a is not None and value_a == value_b:
            shared_attributes.append(field)
    for field in COMMERCIAL:
        check(field, getattr(left, field), getattr(right, field), "commercial")
    if left.categoria and right.categoria:
        check("category", left.categoria, right.categoria, "technical")
    if same_ean and left.marca and right.marca:
        check("manufacturer", left.marca, right.marca, "identity")
    if same_code and left.ean_gtin and right.ean_gtin:
        check("ean", left.ean_gtin, right.ean_gtin, "identity")
    if same_ean and left.referencia and right.referencia and left.marca and right.marca and not same_code:
        conflicts.append({"field": "manufacturer_code", "a": sorted(a.codes), "b": sorted(b.codes),
                          "kind": "identity", "critical": True})
    if a.vehicles and b.vehicles and not overlaps:
        conflicts.append({"field": "vehicle_compatibility", "a": [v.model_dump() for v in a.vehicles],
                          "b": [v.model_dump() for v in b.vehicles], "kind": "technical", "critical": True})
    elif (a.vehicles or b.vehicles) and not same_fitment:
        missing.append("vehicle_coverage")

    probability = classifier.probability(vector) if classifier else None
    contributions = {
        "manufacturer": policy.manufacturer_weight if same_maker else 0,
        "lexical": policy.lexical_weight * lexical,
        "technical": policy.technical_weight * len(shared_attributes) / max(1, len(attributes)),
        "vehicle": policy.vehicle_weight * (1 if same_fitment else 0.5 if overlaps else 0),
        "classifier": policy.classifier_weight * (probability or 0),
        "semantic": policy.semantic_weight * max(0, cosine or 0),
    }
    identity_score = max(policy.ean_weight if same_ean else 0, policy.manufacturer_code_weight if same_code else 0)
    # Um sinal forte tem peso mínimo próprio. Sinais fracos orientam apenas a revisão.
    score = round(min(100, max(identity_score, policy.cross_reference_weight if cross_reference or alternate_code else 0,
                               sum(contributions.values()))), 2)
    related = cross_reference or alternate_code or bool(overlaps and shared_attributes) or lexical >= 0.65 or (cosine or 0) >= 0.8
    if any(item["kind"] == "technical" for item in conflicts):
        match_type = MatchType.NOT_MATCH
    elif strong_identity and not any(item["kind"] == "identity" for item in conflicts):
        match_type = MatchType.EXACT_MATCH
    elif related:
        match_type = MatchType.SIMILAR
    else:
        match_type = MatchType.UNKNOWN

    if conflicts:
        decision = Decision.BLOCKED
    elif score >= policy.automatic_threshold and match_type == MatchType.EXACT_MATCH and not missing:
        decision = Decision.AUTO_APPROVED
    elif score >= policy.review_threshold and (strong_identity or related):
        decision = Decision.HUMAN_REVIEW
    else:
        decision = Decision.NOT_APPROVED

    return MatchAssessment(
        confidence_score=score, match_type=match_type, decision=decision, conflicts=conflicts,
        matching_evidence={
            "same_ean": same_ean, "same_manufacturer": same_maker, "same_manufacturer_code": same_code,
            "cross_reference": cross_reference, "alternate_code": alternate_code, "identity_score": identity_score,
            "lexical_similarity": lexical, "semantic_similarity": cosine,
            "shared_technical_attributes": shared_attributes, "vehicle_overlap": overlaps,
            "same_vehicle_coverage": same_fitment, "missing_or_partial": missing,
            "classifier_probability": probability, "classifier_version": classifier.version if classifier else None,
            "score_contributions": contributions, "policy": policy.model_dump(),
            "attribute_normalization": {
                "a": [asdict(row) for row in a.attribute_normalization],
                "b": [asdict(row) for row in b.attribute_normalization],
            },
        },
    )
