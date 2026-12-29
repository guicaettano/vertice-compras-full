"""Memória histórica de cotações, aprovações, compras e cenários por loja."""
from datetime import datetime
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models.entities import PurchaseMemory, new_id
from .repository import is_valid_memory, iso_or_none


def _serialize(row: PurchaseMemory) -> dict[str, Any]:
    return {
        "id": row.id,
        "loja_id": row.loja_id,
        "ciclo_id": row.ciclo_id,
        "sku_interno": row.sku_interno,
        "fornecedor_cnpj": row.fornecedor_cnpj,
        "tipo_registro": row.tipo_registro,
        "quantidade": row.quantidade,
        "valor_unitario_centavos": row.valor_unitario_centavos,
        "valor_total_centavos": row.valor_total_centavos,
        "unidade": row.unidade,
        "decisao_comprador": row.decisao_comprador,
        "motivo_rejeicao": row.motivo_rejeicao,
        "detalhes": row.detalhes,
        "origem": row.origem,
        "escopo": row.escopo,
        "validade_ate": iso_or_none(row.validade_ate),
        "criado_em": iso_or_none(row.criado_em),
        "vigente": is_valid_memory(row.validade_ate),
    }


def record_purchase_memory(
    session: Session,
    *,
    loja_id: str,
    sku_interno: str,
    tipo_registro: str,
    origem: str,
    ciclo_id: str | None = None,
    fornecedor_cnpj: str | None = None,
    quantidade: int | None = None,
    valor_unitario_centavos: int | None = None,
    valor_total_centavos: int | None = None,
    unidade: str | None = None,
    decisao_comprador: str | None = None,
    motivo_rejeicao: str | None = None,
    detalhes: dict[str, Any] | None = None,
    escopo: str = "loja",
    validade_ate: datetime | None = None,
) -> dict[str, Any]:
    if tipo_registro not in {"cotado", "aprovado", "comprado", "rejeitado", "cenario"}:
        raise ValueError("Tipo de registro histórico inválido.")
    row = PurchaseMemory(
        id=new_id(),
        loja_id=loja_id,
        ciclo_id=ciclo_id,
        sku_interno=sku_interno,
        fornecedor_cnpj=fornecedor_cnpj,
        tipo_registro=tipo_registro,
        quantidade=quantidade,
        valor_unitario_centavos=valor_unitario_centavos,
        valor_total_centavos=valor_total_centavos,
        unidade=unidade,
        decisao_comprador=decisao_comprador,
        motivo_rejeicao=motivo_rejeicao,
        detalhes=detalhes or {},
        origem=origem,
        escopo=escopo,
        validade_ate=validade_ate,
    )
    session.add(row)
    session.flush()
    return _serialize(row)


def list_purchase_memory(
    session: Session,
    *,
    loja_id: str,
    sku_interno: str | None = None,
    fornecedor_cnpj: str | None = None,
    tipo_registro: str | None = None,
    limit: int = 50,
) -> list[dict[str, Any]]:
    query = select(PurchaseMemory).where(PurchaseMemory.loja_id == loja_id)
    if sku_interno:
        query = query.where(PurchaseMemory.sku_interno == sku_interno)
    if fornecedor_cnpj:
        query = query.where(PurchaseMemory.fornecedor_cnpj == fornecedor_cnpj)
    if tipo_registro:
        query = query.where(PurchaseMemory.tipo_registro == tipo_registro)
    query = query.order_by(PurchaseMemory.criado_em.desc()).limit(limit)
    return [_serialize(r) for r in session.scalars(query)]
