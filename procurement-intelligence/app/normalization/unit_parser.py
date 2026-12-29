"""Interpretação da unidade de venda e do conteúdo declarado."""
import re
from decimal import Decimal

from app.normalization.price_parser import parse_price
from app.normalization.text_normalizer import normalize
from app.pricing.unit_converter import UNITS_BASE, convert

PACKAGES = frozenset({"caixa", "saco", "pacote", "fardo", "rolo", "lata", "frasco",
                      "kit", "jogo", "par", "balde", "cartela", "tambor", "blister"})
NUMBER = r"\d+(?:\.\d+)?"
AMOUNT = re.compile(rf"\b({NUMBER})\s+({'|'.join(UNITS_BASE)})\b")
PACKAGE = re.compile(rf"\b({'|'.join(sorted(PACKAGES))})\b")
COUNT = re.compile(rf"^\s*(?:(?:com|de|c)\s+)?({NUMBER})(?:\s+unidade)?(?:$|\s)")


def parse_unit(description: str, unit: str | None = None, packaging: str | None = None,
               content: str | None = None) -> tuple[str | None, str | None, Decimal | None]:
    """Resolve a unidade comparável, tipo de embalagem e conteúdo por venda."""
    text = normalize(description)
    sold = normalize(unit or "")
    pack_text = normalize(packaging or "")
    package_match = PACKAGE.search(pack_text) or PACKAGE.search(sold) or PACKAGE.search(text)
    package = package_match[0] if package_match else None
    if pack_text and package is None and pack_text != "unidade":
        return sold or None, pack_text, None
    if package and sold == package and normalize(content or "") == f"1 {package}":
        return package, package, Decimal(1)
    measures = [match for match in AMOUNT.finditer(text)
                if match[2] not in {"milimetro", "centimetro", "polegada"}]
    declared = AMOUNT.search(normalize(content or "")) or AMOUNT.search(pack_text)
    after_package = text[package_match.end():] if package_match and package_match.string == text else ""
    if declared:
        base, quantity = convert(Decimal(declared[1]), declared[2])
        return base, package, quantity
    if content:
        amount = parse_price(content)
        if amount is not None:
            base, quantity = convert(amount, sold if sold in UNITS_BASE else "unidade")
            return base, package, quantity
    if re.search(rf"\b{NUMBER}\s*x\s*{NUMBER}\b", text) and package:
        return None, package, None
    if package and measures:
        explicit = AMOUNT.match(re.sub(r"^\s*(?:(?:com|de|c)\s+)?", "", after_package))
        if explicit or len(measures) == 1:
            measure = explicit or measures[0]
            base, quantity = convert(Decimal(measure[1]), measure[2])
            return base, package, quantity
    if package:
        inline = PACKAGE.search(pack_text)
        count = COUNT.match(pack_text[inline.end():] if inline else after_package)
        return ("unidade", package, Decimal(count[1])) if count else (None, package, None)
    if sold in UNITS_BASE and sold != "unidade":
        base, quantity = convert(Decimal(1), sold)
        return base, "avulso", quantity
    if len(measures) == 1:
        base, quantity = convert(Decimal(measures[0][1]), measures[0][2])
        return base, None, quantity
    if sold == "unidade":
        return "unidade", "avulso", Decimal(1)
    return None, None, None

