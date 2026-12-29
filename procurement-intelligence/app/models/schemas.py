"""Contratos de entrada e dados normalizados."""
from datetime import datetime
from decimal import Decimal
from typing import Any, Literal

from pydantic import BaseModel, Field


class SupplierInput(BaseModel):
    nome: str = Field(min_length=1)
    cnpj: str | None = None
    codigo_interno: str | None = None
    contatos: dict[str, str] | None = None
    condicoes_comerciais: dict[str, str] | None = None
    ativo: bool = True


class Terms(BaseModel):
    fornecedor: str | None = None
    cnpj_fornecedor: str | None = None
    data_cotacao: str | None = None
    validade: str | None = None
    moeda: str | None = None
    frete: str | None = None
    impostos: str | None = None
    condicoes_pagamento: str | None = None
    prazo_entrega: str | None = None
    prazo_dias: int | None = Field(default=None, ge=0)
    pagamento_dias: int | None = Field(default=None, ge=0)
    preco_inclui_impostos: bool | None = None
    # Ajustes por unidade de venda explicitamente declarados.
    frete_rateado: Decimal | None = Field(default=None, ge=0)
    imposto_adicional: Decimal | None = Field(default=None, ge=0)
    desconto: Decimal | None = Field(default=None, ge=0)
    observacoes: list[str] = Field(default_factory=list)


class RawItem(BaseModel):
    descricao: str = Field(min_length=1)
    codigo: str | None = None
    codigo_interno: str | None = None
    ean: str | None = None
    referencia: str | None = None
    marca: str | None = None
    modelo: str | None = None
    categoria: str | None = None
    aplicacao: str | None = None
    unidade: str | None = None
    embalagem: str | None = None
    quantidade: str | None = None
    quantidade_disponivel: str | None = None
    conteudo: str | None = None
    preco_unitario: str | None = None
    preco_total: str | None = None
    impostos: str | None = None
    frete_rateado: str | None = None
    page: int = Field(ge=1)
    row: int = Field(ge=1)
    raw: list[str | None] = Field(default_factory=list)


class ItemData(BaseModel):
    original: RawItem
    descricao_normalizada: str
    codigo_interno: str | None = None
    ean_gtin: str | None = None
    referencia: str | None = None
    marca: str | None = None
    modelo: str | None = None
    categoria: str | None = None
    unidade_padronizada: str | None = None
    embalagem: str | None = None
    quantidade_por_embalagem: Decimal | None = None
    quantidade_cotada: Decimal | None = None
    quantidade_disponivel: Decimal | None = None
    especificacoes: dict[str, str] = Field(default_factory=dict)
    preco_original: Decimal | None = None
    preco_unitario_padronizado: Decimal | None = None
    preco_total: Decimal | None = None
    frete_rateado: Decimal | None = None
    impostos: str | None = None
    ausencias: list[str] = Field(default_factory=list)
    avisos: list[str] = Field(default_factory=list)


class ItemCorrection(BaseModel):
    """Campos confirmados por uma pessoa para uma linha específica."""
    unidade: str | None = None
    embalagem: str | None = None
    conteudo: str | None = None
    preco_unitario: str | None = None
    preco_total: str | None = None


class MappingInput(BaseModel):
    colunas: dict[str, int] = Field(default_factory=dict)
    perfil: str | None = None
    fornecedor_id: str | None = None
    primeiras_linhas: int = Field(default=0, ge=0)
    termos: Terms | None = None
    correcoes: dict[str, ItemCorrection] = Field(default_factory=dict)


class PurchaseLine(BaseModel):
    oferta_id: str = Field(min_length=1)
    quantidade: int = Field(gt=0, strict=True)


class PurchaseRequest(BaseModel):
    itens: list[PurchaseLine] = Field(min_length=1)


class ManualPair(BaseModel):
    oferta_a_id: str = Field(min_length=1)
    oferta_b_id: str = Field(min_length=1)
    observacao: str | None = Field(default=None, max_length=500)


class ManualPairsRequest(BaseModel):
    pares: list[ManualPair] = Field(min_length=1)


class ReviewInput(BaseModel):
    decisao: Literal["aprovar", "rejeitar", "criar_canonico"]
    revisado_por: str = Field(min_length=1)
    nota: str | None = None
    item_id: str | None = None
    apresentacao_confirmada: Literal["jogo", "kit", "par"] | None = None


class CanonicalInput(BaseModel):
    item_id: str
    nome: str | None = None
    usuario: str = Field(min_length=1)


class MergeInput(BaseModel):
    origem_id: str
    usuario: str = Field(min_length=1)
    justificativa: str = Field(min_length=1)


class SupplierRecord(SupplierInput):
    id: str


class QuoteRecord(BaseModel):
    id: str
    lote_id: str
    fornecedor_id: str | None
    arquivo_pdf: str
    status: str
    termos: Terms
    texto_bruto: list[str]
    avisos: list[str]
    mapeamento: MappingInput


class BatchRecord(BaseModel):
    id: str
    status: str
    criado_em: datetime
    cotacoes: list[QuoteRecord]


class QuoteItemRecord(BaseModel):
    id: str
    cotacao_id: str
    item_canonico_id: str | None
    pagina: int
    linha: int
    status_matching: str
    dados: ItemData


class CanonicalRecord(BaseModel):
    id: str
    nome_padronizado: str
    descricao_padronizada: str
    atributos: dict[str, Any]
    status: str
    criado_em: datetime
    atualizado_em: datetime
    aliases: list[dict[str, str | None]]
    estatisticas_precos: list[dict[str, Any]]


class MatchRecord(BaseModel):
    id: str
    lote_id: str
    item_a_id: str
    item_b_id: str
    item_canonico_id: str | None
    status: str
    dados: dict[str, Any]
    revisado_por: str | None
    decisao_humana: str | None
    criado_em: datetime


class PriceRecord(BaseModel):
    item_origem_id: str
    item_canonico_id: str
    fornecedor_id: str
    data_cotacao: str | None
    preco_unitario: Decimal
    unidade: str
    moeda: str | None
    condicoes_comerciais: Terms

