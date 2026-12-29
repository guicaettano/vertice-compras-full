"""Composição das camadas e aplicação da política de decisão."""
from typing import Any

from app.matching.feature_builder import features
from app.matching.ml_matcher import MLMatcher
from app.matching.rule_matcher import compatibility, identifiers
from app.matching.sprocket_matcher import sprocket_key
from app.models.schemas import ItemData

AUTO = "MATCH_AUTOMATICO"
REVIEW = "REVISAO_HUMANA"
NONE = "SEM_CORRESPONDENCIA"
RULES_VERSION = 2


def assess(a: ItemData, b: ItemData, cosine: float | None = None,
           model: MLMatcher | None = None, alias: bool = False) -> dict[str, Any]:
    """Pontua a identidade e mantém a compatibilidade como condição independente."""
    vector = features(a, b, cosine)
    lexical = float(vector["score_wratio"] or 0) / 100
    same_text = a.descricao_normalizada == b.descricao_normalizada
    codes = identifiers(a, b)
    differences = compatibility(a, b)
    probability = model.probability(vector) if model else None
    heuristic = max(lexical, 0.7 if (vector["score_token_set_ratio"] or 0) >= 85 else 0)
    if not same_text:
        heuristic = min(heuristic, 0.94)
    score = 1.0 if codes or alias else probability if probability is not None else heuristic
    sprocket = sprocket_key(a)
    sprocket_suggestion = bool(sprocket and sprocket == sprocket_key(b) and not same_text and not codes and not alias)
    if sprocket_suggestion:
        score = min(0.94, max(0.70, score))
    if score >= 0.95 and not differences:
        status = AUTO
        reason = "Vínculo de identidade e atributos críticos compatíveis"
    elif score >= 0.70:
        status = REVIEW
        if differences:
            reason = "Verificar " + ", ".join(differences)
        elif sprocket_suggestion:
            reason = "Coroa com mesma marca, moto e número de dentes. Confirme a referência."
        else:
            reason = "Evidência de identidade insuficiente"
    else:
        status = NONE
        reason = "Evidência de identidade abaixo do limiar"
    return {
        "score": score, "score_rapidfuzz": lexical, "score_embedding": cosine,
        "probabilidade_modelo": probability, "status": status, "justificativa": reason,
        "versao_modelo": model.version if model else None, "versao_regras": RULES_VERSION,
        "evidencias": {"features": vector, "identificadores": codes, "alias_catalogo": alias,
                      "coroa_compativel": sprocket if sprocket_suggestion else None,
                      "divergencias": differences, "a": a.model_dump(mode="json"),
                      "b": b.model_dump(mode="json")},
    }

