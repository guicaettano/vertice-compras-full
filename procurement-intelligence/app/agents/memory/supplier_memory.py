"""Memória comercial e operacional de fornecedores por loja."""
from datetime import datetime
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models.entities import SupplierMemory, new_id, now
from .repository import is_valid_memory, iso_or_none


def _serialize(row: SupplierMemory) -> dict[str, Any]:
    return {
        "id": row.id,
        "loja_id": row.loja_id,
        "fornecedor_cnpj": row.fornecedor_cnpj,
        "fornecedor_nome": row.fornecedor_nome,
        "categorias": row.categorias,
        "condicoes_comerciais": row.condicoes_comerciais,
        "minimo_centavos": row.minimo_centavos,
        "prazo_medio_dias": row.prazo_medio_dias,
        "condicao_frete": row.condicao_frete,
        "historico_respostas": row.historico_respostas,
        "desempenho": row.desempenho,
        "origem": row.origem,
        "escopo": row.escopo,
        "validade_ate": iso_or_none(row.validade_ate),
        "criado_em": iso_or_none(row.criado_em),
        "atualizado_em": iso_or_none(row.atualizado_em),
        "vigente": is_valid_memory(row.validade_ate),
    }


def upsert_supplier_memory(
    session: Session,
    *,
    loja_id: str,
    fornecedor_cnpj: str,
    fornecedor_nome: str,
    origem: str,
    categorias: list[str] | None = None,
    condicoes_comerciais: dict[str, Any] | None = None,
    minimo_centavos: int | None = None,
    prazo_medio_dias: int | None = None,
    condicao_frete: str | None = None,
    resposta_evento: dict[str, Any] | None = None,
    desempenho: dict[str, Any] | None = None,
    validade_ate: datetime | None = None,
) -> dict[str, Any]:
    row = session.scalar(
        select(SupplierMemory).where(
            SupplierMemory.loja_id == loja_id,
            SupplierMemory.fornecedor_cnpj == fornecedor_cnpj,
        )
    )
    if row is None:
        row = SupplierMemory(
            id=new_id(),
            loja_id=loja_id,
            fornecedor_cnpj=fornecedor_cnpj,
            fornecedor_nome=fornecedor_nome,
            categorias=list(dict.fromkeys(categorias or [])),
            condicoes_comerciais=condicoes_comerciais or {},
            minimo_centavos=minimo_centavos,
            prazo_medio_dias=prazo_medio_dias,
            condicao_frete=condicao_frete,
            historico_respostas=[resposta_evento] if resposta_evento else [],
            desempenho=desempenho or {},
            origem=origem,
            escopo="loja",
            validade_ate=validade_ate,
        )
        session.add(row)
    else:
        row.fornecedor_nome = fornecedor_nome
        if categorias:
            row.categorias = list(dict.fromkeys([*(row.categorias or []), *categorias]))
        if condicoes_comerciais:
            row.condicoes_comerciais = {**(row.condicoes_comerciais or {}), **condicoes_comerciais}
        if minimo_centavos is not None:
            row.minimo_centavos = minimo_centavos
        if prazo_medio_dias is not None:
            row.prazo_medio_dias = prazo_medio_dias
        if condicao_frete is not None:
            row.condicao_frete = condicao_frete
        if resposta_evento:
            row.historico_respostas = [resposta_evento, *(row.historico_respostas or [])][:50]
        if desempenho:
            row.desempenho = {**(row.desempenho or {}), **desempenho}
        row.origem = origem
        if validade_ate is not None:
            row.validade_ate = validade_ate
        row.atualizado_em = now()
    session.flush()
    return _serialize(row)


def get_supplier_memory(session: Session, *, loja_id: str, fornecedor_cnpj: str) -> dict[str, Any] | None:
    row = session.scalar(
        select(SupplierMemory).where(
            SupplierMemory.loja_id == loja_id,
            SupplierMemory.fornecedor_cnpj == fornecedor_cnpj,
        )
    )
    return _serialize(row) if row else None


def list_supplier_memories(session: Session, *, loja_id: str) -> list[dict[str, Any]]:
    rows = session.scalars(
        select(SupplierMemory)
        .where(SupplierMemory.loja_id == loja_id)
        .order_by(SupplierMemory.fornecedor_nome)
    )
    return [_serialize(r) for r in rows]
