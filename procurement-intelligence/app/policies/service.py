"""Persistência e publicação versionada de políticas por loja."""
import hashlib
import json
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app import replenishment as operation
from app.models.entities import StorePolicyVersion, new_id, now
from app.storage.repositories import Conflict, Missing
from .schema import StoreId, StorePolicySchema


def _digest(data: dict[str, Any]) -> str:
    return hashlib.sha256(
        json.dumps(data, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()


def _serialize(record: StorePolicyVersion) -> dict[str, Any]:
    return {
        "id": record.id,
        "loja_id": record.loja_id,
        "versao": record.versao,
        "estado": record.estado,
        "vigente": record.vigente,
        "parametros": record.parametros,
        "instrucao_origem": record.instrucao_origem,
        "autor": record.autor,
        "aprovador": record.aprovador,
        "resumo_sha256": record.resumo_sha256,
        "criado_em": operation.iso(record.criado_em),
        "publicado_em": operation.iso(record.publicado_em) if record.publicado_em else None,
    }


def get_active_policy(session: Session, loja_id: StoreId) -> dict[str, Any]:
    record = session.scalar(
        select(StorePolicyVersion)
        .where(StorePolicyVersion.loja_id == loja_id, StorePolicyVersion.vigente.is_(True))
        .order_by(StorePolicyVersion.versao.desc())
        .limit(1)
    )
    if record:
        return _serialize(record)
    default = StorePolicySchema(loja_id=loja_id).model_dump(mode="json")
    return {
        "id": None,
        "loja_id": loja_id,
        "versao": 0,
        "estado": "padrao",
        "vigente": True,
        "parametros": default,
        "instrucao_origem": None,
        "autor": "sistema",
        "aprovador": None,
        "resumo_sha256": _digest(default),
        "criado_em": None,
        "publicado_em": None,
    }


def list_policies(session: Session, loja_id: StoreId | None = None) -> list[dict[str, Any]]:
    query = select(StorePolicyVersion).order_by(StorePolicyVersion.loja_id, StorePolicyVersion.versao.desc())
    if loja_id:
        query = query.where(StorePolicyVersion.loja_id == loja_id)
    return [_serialize(row) for row in session.scalars(query)]


def get_policy(session: Session, policy_id: str) -> dict[str, Any]:
    record = session.get(StorePolicyVersion, policy_id)
    if not record:
        raise Missing("Versão de política não encontrada.")
    return _serialize(record)


def create_policy_draft(
    session: Session,
    loja_id: StoreId,
    parametros: StorePolicySchema,
    autor: str,
    instrucao: str | None = None,
) -> dict[str, Any]:
    if parametros.loja_id != loja_id:
        raise ValueError("A loja dos parâmetros diverge da loja solicitada.")
    latest = session.scalar(
        select(StorePolicyVersion.versao)
        .where(StorePolicyVersion.loja_id == loja_id)
        .order_by(StorePolicyVersion.versao.desc())
        .limit(1)
    )
    next_version = (latest or 0) + 1
    payload = parametros.model_dump(mode="json")
    record = StorePolicyVersion(
        id=new_id(),
        loja_id=loja_id,
        versao=next_version,
        estado="rascunho",
        parametros=payload,
        instrucao_origem=instrucao,
        autor=autor,
        aprovador=None,
        resumo_sha256=_digest(payload),
        vigente=False,
    )
    session.add(record)
    session.flush()
    return _serialize(record)


def publish_policy(session: Session, policy_id: str, aprovador: str, nota: str | None = None) -> dict[str, Any]:
    record = session.get(StorePolicyVersion, policy_id)
    if not record:
        raise Missing("Versão de política não encontrada.")
    if record.estado == "publicada" and record.vigente:
        return _serialize(record)
    if record.estado != "rascunho":
        raise Conflict("Somente um rascunho validado pode ser publicado.")
    # Valida novamente o JSON salvo antes de promover a versão vigente.
    StorePolicySchema.model_validate(record.parametros)
    for old in session.scalars(
        select(StorePolicyVersion).where(
            StorePolicyVersion.loja_id == record.loja_id,
            StorePolicyVersion.vigente.is_(True),
        )
    ):
        old.vigente = False
        old.estado = "arquivada"
    record.estado = "publicada"
    record.vigente = True
    record.aprovador = aprovador
    record.publicado_em = now()
    if nota:
        record.instrucao_origem = f"{record.instrucao_origem or ''}\nAprovação: {nota}".strip()
    session.flush()
    return _serialize(record)
