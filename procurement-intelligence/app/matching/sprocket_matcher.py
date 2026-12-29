"""Recuperação de coroas de transmissão com aplicação e dentes declarados."""
import re

from app.models.schemas import ItemData

PART = re.compile(r"\b(?:coroa|engrenagem traseira)\b")
VEHICLE = re.compile(r"\b(titan|fan|start|bros|factor|fazer|lander)\s*(\d{3})\b")
TEETH = re.compile(r"\b(\d{2,3})\s*(?:dentes|d)\b")


def sprocket_key(item: ItemData) -> tuple[str, str, str, str] | None:
    """Exige marca, um modelo com cilindrada e uma contagem de dentes."""
    text = item.descricao_normalizada
    if not item.marca or not PART.search(text):
        return None
    vehicles = set(VEHICLE.findall(text))
    teeth = set(TEETH.findall(text))
    if len(vehicles) == len(teeth) == 1:
        model, engine = next(iter(vehicles))
        return item.marca, model, engine, next(iter(teeth))
    return None
