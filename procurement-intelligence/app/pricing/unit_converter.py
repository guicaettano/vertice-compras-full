"""Unidades base e quantidades físicas."""
from decimal import Decimal

UNITS_BASE = {
    "unidade": ("unidade", Decimal(1)),
    "quilograma": ("quilograma", Decimal(1)), "grama": ("quilograma", Decimal("0.001")),
    "litro": ("litro", Decimal(1)), "mililitro": ("litro", Decimal("0.001")),
    "metro": ("metro", Decimal(1)), "centimetro": ("metro", Decimal("0.01")),
    "milimetro": ("metro", Decimal("0.001")), "polegada": ("metro", Decimal("0.0254")),
}


def convert(quantity: Decimal, unit: str) -> tuple[str, Decimal]:
    """Converte uma quantidade para a unidade base da dimensão."""
    base, factor = UNITS_BASE[unit]
    return base, quantity * factor

