"""Consultas e conversão de entidades para respostas serializáveis."""
from typing import Any, TypeVar

from fastapi.encoders import jsonable_encoder
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models.entities import Audit, Base, Correspondence, Quote, QuoteItem
from app.models.schemas import ItemData

E = TypeVar("E", bound=Base)


class Missing(LookupError):
    pass


class Conflict(ValueError):
    pass


def require(session: Session, entity: type[E], key: str) -> E:
    """Carrega a entidade identificada ou sinaliza ausência."""
    result = session.get(entity, key)
    if result is None:
        raise Missing(f"{entity.__name__} {key} não encontrado")
    return result


def serialize(row: Base) -> dict[str, Any]:
    """Converte exclusivamente as colunas públicas da entidade."""
    return jsonable_encoder({column.key: getattr(row, column.key)
                            for column in row.__table__.columns if column.key != "arquivo_local"})


def item_data(item: QuoteItem) -> ItemData:
    """Carrega uma oferta validada."""
    return ItemData.model_validate(item.dados)


def quote_rows(session: Session, batch_id: str) -> list[Quote]:
    """Lista documentos pertencentes ao lote."""
    return list(session.scalars(select(Quote).where(Quote.lote_id == batch_id).order_by(Quote.arquivo_pdf, Quote.id)))


def batch_items(session: Session, batch_id: str) -> list[QuoteItem]:
    """Lista itens do lote em ordem de origem."""
    return list(session.scalars(select(QuoteItem).join(Quote).where(Quote.lote_id == batch_id)
                                .order_by(Quote.arquivo_pdf, QuoteItem.pagina, QuoteItem.linha, QuoteItem.id)))


def batch_matches(session: Session, batch_id: str) -> list[Correspondence]:
    """Lista as correspondências e decisões do lote."""
    return list(session.scalars(select(Correspondence).where(Correspondence.lote_id == batch_id)
                                .order_by(Correspondence.criado_em, Correspondence.id)))


def audit(session: Session, decision: str, evidence: dict[str, Any], batch: str | None = None,
          user: str | None = None, version: str | None = None) -> None:
    """Persiste um evento de auditoria na mesma transação da decisão."""
    session.add(Audit(lote_id=batch, decisao=decision, evidencias=jsonable_encoder(evidence),
                      usuario=user, versao_modelo=version))

