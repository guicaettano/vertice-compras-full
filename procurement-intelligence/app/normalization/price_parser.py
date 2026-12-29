"""Conversão decimal de valores de cotação."""
import re
from decimal import Decimal, InvalidOperation


def parse_price(value: str | None) -> Decimal | None:
    """Converte BRL e decimal com ponto, preservando precisão."""
    if value is None or not value.strip():
        return None
    text = "".join(value.upper().replace("R$", "").split())
    if re.fullmatch(r"(?:\d+|\d{1,3}(?:\.\d{3})+),\d+", text):
        text = text.replace(".", "").replace(",", ".")
    elif re.fullmatch(r"\d{1,3}(?:\.\d{3}){2,}", text):
        text = text.replace(".", "")
    if not re.fullmatch(r"\d+(?:\.\d+)?", text):
        raise ValueError(f"valor numérico inválido: {value!r}")
    try:
        return Decimal(text)
    except InvalidOperation as exc:
        raise ValueError(f"valor numérico inválido: {value!r}") from exc

