"""Utilitários base de isolamento por loja e validade de memória."""
from datetime import datetime, timezone

from app.models.entities import now


def is_valid_memory(validade_ate: datetime | None, revogado_em: datetime | None = None) -> bool:
    if revogado_em is not None:
        return False
    if validade_ate is None:
        return True
    ref = validade_ate if validade_ate.tzinfo is not None else validade_ate.replace(tzinfo=timezone.utc)
    return ref >= now()


def iso_or_none(dt: datetime | None) -> str | None:
    return dt.isoformat() if dt else None
