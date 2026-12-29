"""Carregamento de modelo com versão e contrato de features."""
import json
from pathlib import Path
from typing import Any


def load_model(path: Path) -> tuple[Any, dict[str, Any]] | None:
    """Lê o modelo e seu esquema de entrada de um único arquivo atômico."""
    if not path.exists():
        return None
    from lightgbm import Booster

    data = json.loads(path.read_text(encoding="utf8"))
    return Booster(model_str=data["model"]), data


def predict(model: tuple[Any, dict[str, Any]], features: dict[str, float | None]) -> float:
    """Prevê a probabilidade na ordem utilizada no treino."""
    import pandas as pd

    booster, metadata = model
    frame = pd.DataFrame([features], columns=metadata["features"], dtype=float)
    return float(booster.predict(frame)[0])

