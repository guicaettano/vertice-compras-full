"""Memória de vínculos de produtos, decisões pontuais e rejeições isoladas por loja."""
from datetime import datetime
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models.entities import AgentProductLink, new_id, now
from .repository import is_valid_memory, iso_or_none


def _serialize(link: AgentProductLink) -> dict[str, Any]:
    return {
        "id": link.id,
        "loja_id": link.loja_id,
        "sku_interno": link.sku_interno,
        "fornecedor_cnpj": link.fornecedor_cnpj,
        "codigo_externo": link.codigo_externo,
        "marca": link.marca,
        "referencia": link.referencia,
        "aplicacao": link.aplicacao,
        "unidade": link.unidade,
        "embalagem": link.embalagem,
        "tipo_relacao": link.tipo_relacao,
        "escopo": link.escopo,
        "ciclo_id": link.ciclo_id,
        "evidencias": link.evidencias,
        "decisao_humana": link.decisao_humana,
        "motivo_rejeicao": link.motivo_rejeicao,
        "autor": link.autor,
        "origem": link.origem,
        "validade_ate": iso_or_none(link.validade_ate),
        "revogado_em": iso_or_none(link.revogado_em),
        "criado_em": iso_or_none(link.criado_em),
        "vigente": is_valid_memory(link.validade_ate, link.revogado_em),
    }


def record_product_link(
    session: Session,
    *,
    loja_id: str,
    sku_interno: str,
    tipo_relacao: str,
    autor: str,
    origem: str,
    fornecedor_cnpj: str | None = None,
    codigo_externo: str | None = None,
    marca: str | None = None,
    referencia: str | None = None,
    aplicacao: str | None = None,
    unidade: str | None = None,
    embalagem: int | None = None,
    escopo: str = "pontual",
    ciclo_id: str | None = None,
    evidencias: dict[str, Any] | None = None,
    decisao_humana: str | None = None,
    motivo_rejeicao: str | None = None,
    validade_ate: datetime | None = None,
) -> dict[str, Any]:
    """Registra vínculo técnico ou decisão pontual. Alternativa nunca vira equivalência permanente automaticamente."""
    if tipo_relacao == "alternativa" and escopo in {"loja", "loja_autorizada"} and not decisao_humana:
        raise ValueError("Alternativa permanente exige decisão humana explícita.")
    if tipo_relacao == "alternativa":
        effective_scope = escopo if escopo == "loja_autorizada" else "pontual"
    else:
        effective_scope = escopo

    record = AgentProductLink(
        id=new_id(),
        loja_id=loja_id,
        sku_interno=sku_interno,
        fornecedor_cnpj=fornecedor_cnpj,
        codigo_externo=codigo_externo,
        marca=marca,
        referencia=referencia,
        aplicacao=aplicacao,
        unidade=unidade,
        embalagem=embalagem,
        tipo_relacao=tipo_relacao,
        escopo=effective_scope,
        ciclo_id=ciclo_id,
        evidencias=evidencias or {},
        decisao_humana=decisao_humana,
        motivo_rejeicao=motivo_rejeicao,
        autor=autor,
        origem=origem,
        validade_ate=validade_ate,
    )
    session.add(record)
    session.flush()
    return _serialize(record)


def find_product_links(
    session: Session,
    *,
    loja_id: str,
    sku_interno: str | None = None,
    fornecedor_cnpj: str | None = None,
    ciclo_id: str | None = None,
    incluir_expirados: bool = False,
    conflitos_atuais: list[str] | None = None,
) -> list[dict[str, Any]]:
    """Consulta vínculos da loja respeitando escopo e prevalência de conflitos atuais."""
    query = select(AgentProductLink).where(AgentProductLink.loja_id == loja_id)
    if sku_interno:
        query = query.where(AgentProductLink.sku_interno == sku_interno)
    if fornecedor_cnpj:
        query = query.where(AgentProductLink.fornecedor_cnpj == fornecedor_cnpj)
    query = query.order_by(AgentProductLink.criado_em.desc())

    results = []
    for row in session.scalars(query):
        item = _serialize(row)
        if not incluir_expirados and not item["vigente"]:
            continue
        if item["escopo"] == "pontual" and not (
            (ciclo_id and item["ciclo_id"] == ciclo_id) or (incluir_expirados and not ciclo_id)
        ):
            continue
        if conflitos_atuais and item["tipo_relacao"] in {"mesma_peca", "alternativa"}:
            # Conflito técnico atual prevalece sobre qualquer memória anterior.
            item["suspenso_por_conflito"] = True
            item["conflitos_atuais"] = list(conflitos_atuais)
        else:
            item["suspenso_por_conflito"] = False
        results.append(item)
    return results


def revoke_product_link(session: Session, *, loja_id: str, link_id: str, motivo: str) -> dict[str, Any] | None:
    record = session.get(AgentProductLink, link_id)
    if not record or record.loja_id != loja_id:
        return None
    record.revogado_em = now()
    record.motivo_rejeicao = motivo
    session.flush()
    return _serialize(record)
