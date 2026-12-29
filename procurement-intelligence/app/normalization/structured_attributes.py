"""Vocabulário controlado para atributos técnicos informados em colunas."""
from dataclasses import dataclass
from decimal import Decimal
from typing import Literal

from app.normalization.text_normalizer import normalize

TECHNICAL_VOCABULARY = {
    "material": {"inox": frozenset({"inox", "aco inox", "aco inoxidavel", "stainless steel"})},
}
DEFAULT_ATTRIBUTE_SYNONYMS = {"material": {"aco inox": "inox", "aco inoxidavel": "inox"}}


def normalize_synonym_config(configured: dict[str, dict[str, str]]) -> dict[str, dict[str, str]]:
    """Aceita aliases apenas dentro de grupos técnicos revisados."""
    result = {field: dict(values) for field, values in DEFAULT_ATTRIBUTE_SYNONYMS.items()}
    for field, entries in configured.items():
        if field not in TECHNICAL_VOCABULARY:
            raise ValueError(f"Atributo sem vocabulário técnico cadastrado: {field}")
        for raw_alias, raw_target in entries.items():
            alias, target = normalize(raw_alias), normalize(raw_target)
            if alias not in TECHNICAL_VOCABULARY[field].get(target, ()):
                raise ValueError(f"Sinônimo fora do vocabulário permitido para {field}: {raw_alias}")
            result[field][alias] = target
    return result


@dataclass(frozen=True)
class AttributeNormalization:
    source_field: str
    attribute: str
    original: str | int | Decimal | bool
    canonical: str
    source: Literal["technical_attributes"] = "technical_attributes"
    rule: Literal["format", "default_synonym", "configured_synonym"] = "format"
