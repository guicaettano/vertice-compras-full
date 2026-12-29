"""Perfis declarativos para colunas e cabeçalhos de fornecedores."""
from pathlib import Path

from pydantic import BaseModel, Field

from app.config import ROOT


class Profile(BaseModel):
    nome: str
    detectar: str = ""
    colunas: dict[str, int] = Field(default_factory=dict)
    cabecalho: bool = True
    limites_x: list[float] = Field(default_factory=list)
    termos: dict[str, str] = Field(default_factory=dict)
    constantes: dict[str, str | bool] = Field(default_factory=dict)
    juntar: list[str] = Field(default_factory=list)
    referencia_por_codigo: bool = False


def profiles(directory: Path = ROOT / "profiles") -> dict[str, Profile]:
    """Carrega arquivos JSON com validação de esquema."""
    return {file.stem: Profile.model_validate_json(file.read_text(encoding="utf8"))
            for file in sorted(directory.glob("*.json"))}

