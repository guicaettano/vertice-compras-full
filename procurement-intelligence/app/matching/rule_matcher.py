"""Vínculos fortes e limites de compatibilidade."""
import re

from app.models.schemas import ItemData

DASHED_REFERENCE = re.compile(r"(?:[a-z0-9]*[a-z]-[0-9][a-z0-9]*|[a-z0-9]*[0-9]-[a-z][a-z0-9]*)")


def same_reference(a: ItemData, b: ItemData) -> bool:
    """Aceita hífen entre letras e números quando o outro código é compacto."""
    if not (a.marca and a.marca == b.marca and a.referencia and b.referencia):
        return False
    return matching_codes(a.referencia, b.referencia)


def matching_codes(left: str, right: str) -> bool:
    """Compara códigos normalizados dentro de um fabricante já identificado."""
    if left == right:
        return True
    return any(DASHED_REFERENCE.fullmatch(dashed) and dashed.replace("-", "") == compact
               for dashed, compact in ((left, right), (right, left)))


def identifiers(a: ItemData, b: ItemData) -> list[str]:
    """Encontra identificadores de escopo compartilhado."""
    matches = [key for key in ("ean_gtin", "codigo_interno")
               if (value := getattr(a, key)) and value == getattr(b, key)]
    if same_reference(a, b):
        matches.append("referencia")
    return matches


def compatibility(a: ItemData, b: ItemData) -> dict[str, dict[str, object]]:
    """Distingue conflitos de atributos críticos que precisam de confirmação."""
    differences = {}
    for key in ("unidade_padronizada", "embalagem", "quantidade_por_embalagem",
                "ean_gtin", "codigo_interno", "referencia", "marca", "modelo", "categoria"):
        left, right = getattr(a, key), getattr(b, key)
        if key == "referencia" and left != right and same_reference(a, b):
            continue
        required = key in {"unidade_padronizada", "embalagem", "quantidade_por_embalagem"}
        if left != right and (required or (left is not None and right is not None)):
            differences[key] = {"a": left, "b": right,
                                "tipo": "ausente" if None in (left, right) else "conflito"}
        elif required and (left is None or left == 0):
            differences[key] = {"a": left, "b": right, "tipo": "ausente"}
    for key in sorted(a.especificacoes.keys() | b.especificacoes.keys()):
        left, right = a.especificacoes.get(key), b.especificacoes.get(key)
        if left != right:
            partial = key == "classe" and left and right and (
                left.startswith(right + " ") or right.startswith(left + " "))
            differences[key] = {"a": left, "b": right,
                                "tipo": "ausente" if None in (left, right) or partial else "conflito"}
    return differences

