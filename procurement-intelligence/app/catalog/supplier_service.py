"""Cadastro de fornecedores e identificação pelo cabeçalho."""
import re

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models.entities import Supplier
from app.models.schemas import SupplierInput
from app.normalization.text_normalizer import normalize
from app.storage.repositories import Conflict


def save_supplier(session: Session, data: SupplierInput, existing: Supplier | None = None) -> Supplier:
    """Cria ou atualiza o cadastro sem duplicar a chave normalizada."""
    key = normalize(data.nome)
    if not key:
        raise ValueError("Nome de fornecedor vazio")
    duplicate = session.scalar(select(Supplier).where(Supplier.chave_nome == key))
    if duplicate is not None and duplicate != existing:
        raise Conflict("Já existe fornecedor com esse nome")
    supplier = existing or Supplier()
    for field, value in data.model_dump().items():
        setattr(supplier, field, value)
    if supplier.cnpj:
        supplier.cnpj = re.sub(r"\D", "", supplier.cnpj)
        if len(supplier.cnpj) != 14:
            raise ValueError("CNPJ deve conter 14 dígitos")
    supplier.chave_nome = key
    session.add(supplier)
    session.flush()
    return supplier


def identify_supplier(session: Session, name: str | None, cnpj: str | None = None) -> Supplier | None:
    """Reutiliza cadastro existente ou registra apenas o nome declarado."""
    if not name:
        return None
    if cnpj:
        existing = session.scalar(select(Supplier).where(Supplier.cnpj == re.sub(r"\D", "", cnpj)))
        if existing:
            return existing
    key = normalize(name)
    return session.scalar(select(Supplier).where(Supplier.chave_nome == key)) or save_supplier(
        session, SupplierInput(nome=name, cnpj=cnpj))

