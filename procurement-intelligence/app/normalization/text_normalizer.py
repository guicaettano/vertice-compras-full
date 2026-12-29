"""Normalização textual para português brasileiro."""
import re
import unicodedata

UNITS = {
    "un": "unidade", "und": "unidade", "unid": "unidade", "unidades": "unidade",
    "pc": "unidade", "pç": "unidade", "peca": "unidade", "pecas": "unidade",
    "cx": "caixa", "sc": "saco", "pct": "pacote", "rl": "rolo", "jg": "jogo", "pr": "par",
    "kg": "quilograma", "g": "grama", "l": "litro", "ml": "mililitro",
    "mm": "milimetro", "cm": "centimetro", "m": "metro", "pol": "polegada",
    "metros": "metro", "litros": "litro", "pares": "par",
}


def fold(text: str) -> str:
    """Remove diacríticos e converte para minúsculas."""
    return "".join(c for c in unicodedata.normalize("NFKD", text.casefold())
                   if not unicodedata.combining(c))


def normalize(text: str) -> str:
    """Preserva números, frações e decimais significativos."""
    text = fold(text).replace("²", "2").replace("×", "x")
    text = re.sub(r"(?<=\d),(?=\d)", ".", text)
    text = re.sub(r"(?<=\d)(?=(?:kg|ml|mm|cm|un|und|unid|l|g|m|v|w|ah|mah|kva|kw|uf)\b)", " ", text)
    text = re.sub(r"(?<!\d)[./]|[./](?!\d)|[^a-z0-9./]+", " ", text)
    return " ".join(UNITS.get(word, word) for word in text.split())


def identity(text: str | None) -> str | None:
    """Normaliza identificadores sem remover separadores internos."""
    return fold(text.strip()) if text and text.strip() else None

