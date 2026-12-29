"""Entidades relacionais e evidências estruturadas do catálogo."""
from datetime import datetime, timezone
from decimal import Decimal
from typing import Any
from uuid import uuid4

from sqlalchemy import JSON, Boolean, DateTime, ForeignKey, ForeignKeyConstraint, Index, Integer, LargeBinary, Numeric, String, Text, UniqueConstraint
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column


def new_id() -> str:
    """Gera um identificador independente do banco."""
    return uuid4().hex


def now() -> datetime:
    """Registra instantes em UTC."""
    return datetime.now(timezone.utc)


class Base(DeclarativeBase):
    pass


class Supplier(Base):
    __tablename__ = "suppliers"
    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=new_id)
    nome: Mapped[str] = mapped_column(String(240))
    chave_nome: Mapped[str] = mapped_column(String(240), unique=True)
    cnpj: Mapped[str | None] = mapped_column(String(32), unique=True)
    codigo_interno: Mapped[str | None] = mapped_column(String(120))
    contatos: Mapped[dict[str, str] | None] = mapped_column(JSON)
    condicoes_comerciais: Mapped[dict[str, str] | None] = mapped_column(JSON)
    ativo: Mapped[bool] = mapped_column(default=True)


class Batch(Base):
    __tablename__ = "batches"
    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=new_id)
    status: Mapped[str] = mapped_column(String(40), default="RECEBIDA")
    criado_em: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)


class Quote(Base):
    __tablename__ = "quotes"
    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=new_id)
    lote_id: Mapped[str] = mapped_column(ForeignKey("batches.id"), index=True)
    fornecedor_id: Mapped[str | None] = mapped_column(ForeignKey("suppliers.id"), index=True)
    arquivo_pdf: Mapped[str] = mapped_column(String(255))
    arquivo_local: Mapped[str] = mapped_column(String(80), unique=True)
    status: Mapped[str] = mapped_column(String(40), default="RECEBIDA")
    termos: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    texto_bruto: Mapped[list[str]] = mapped_column(JSON, default=list)
    avisos: Mapped[list[str]] = mapped_column(JSON, default=list)
    mapeamento: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)


class Canonical(Base):
    __tablename__ = "canonical_items"
    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=new_id)
    nome_padronizado: Mapped[str] = mapped_column(Text)
    descricao_padronizada: Mapped[str] = mapped_column(Text)
    atributos: Mapped[dict[str, Any]] = mapped_column(JSON)
    status: Mapped[str] = mapped_column(String(24), default="ATIVO")
    criado_em: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)
    atualizado_em: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now, onupdate=now)


class QuoteItem(Base):
    __tablename__ = "quote_items"
    __table_args__ = (UniqueConstraint("cotacao_id", "pagina", "linha"),)
    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=new_id)
    cotacao_id: Mapped[str] = mapped_column(ForeignKey("quotes.id"), index=True)
    item_canonico_id: Mapped[str | None] = mapped_column(ForeignKey("canonical_items.id"), index=True)
    pagina: Mapped[int]
    linha: Mapped[int]
    dados: Mapped[dict[str, Any]] = mapped_column(JSON)


class Correspondence(Base):
    __tablename__ = "correspondences"
    __table_args__ = (UniqueConstraint("lote_id", "item_a_id", "item_b_id"),)
    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=new_id)
    lote_id: Mapped[str] = mapped_column(ForeignKey("batches.id"), index=True)
    item_a_id: Mapped[str] = mapped_column(ForeignKey("quote_items.id"), index=True)
    item_b_id: Mapped[str] = mapped_column(ForeignKey("quote_items.id"), index=True)
    item_canonico_id: Mapped[str | None] = mapped_column(ForeignKey("canonical_items.id"), index=True)
    status: Mapped[str] = mapped_column(String(40), index=True)
    dados: Mapped[dict[str, Any]] = mapped_column(JSON)
    revisado_por: Mapped[str | None] = mapped_column(String(240))
    decisao_humana: Mapped[str | None] = mapped_column(String(40))
    criado_em: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)


class PriceHistory(Base):
    __tablename__ = "price_history"
    item_origem_id: Mapped[str] = mapped_column(ForeignKey("quote_items.id"), primary_key=True)
    item_canonico_id: Mapped[str] = mapped_column(ForeignKey("canonical_items.id"), index=True)
    fornecedor_id: Mapped[str] = mapped_column(ForeignKey("suppliers.id"), index=True)
    data_cotacao: Mapped[str | None] = mapped_column(String(32))
    preco_unitario: Mapped[Decimal] = mapped_column(Numeric(24, 10))
    unidade: Mapped[str] = mapped_column(String(45))
    moeda: Mapped[str | None] = mapped_column(String(12))
    condicoes_comerciais: Mapped[dict[str, Any]] = mapped_column(JSON)


class TrainingLabel(Base):
    __tablename__ = "training_labels"
    correspondencia_id: Mapped[str] = mapped_column(ForeignKey("correspondences.id"), primary_key=True)
    target: Mapped[int]
    item_a: Mapped[dict[str, Any]] = mapped_column(JSON)
    item_b: Mapped[dict[str, Any]] = mapped_column(JSON)
    usuario: Mapped[str] = mapped_column(String(240))
    criado_em: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)


class Audit(Base):
    __tablename__ = "audit_log"
    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=new_id)
    lote_id: Mapped[str | None] = mapped_column(ForeignKey("batches.id"), index=True)
    decisao: Mapped[str] = mapped_column(String(80))
    evidencias: Mapped[dict[str, Any]] = mapped_column(JSON)
    usuario: Mapped[str | None] = mapped_column(String(240))
    versao_modelo: Mapped[str | None] = mapped_column(String(120))
    data: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)


class Product(Base):
    __tablename__ = "products"
    __table_args__ = (UniqueConstraint("supplier_id", "supplier_sku"),)
    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=new_id)
    supplier_id: Mapped[str] = mapped_column(ForeignKey("suppliers.id"))
    supplier_sku: Mapped[str] = mapped_column(String(100))
    manufacturer: Mapped[str | None] = mapped_column(String(240))
    manufacturer_code: Mapped[str | None] = mapped_column(String(100))
    ean: Mapped[str | None] = mapped_column(String(14))
    description: Mapped[str] = mapped_column(Text)
    normalized_description: Mapped[str] = mapped_column(Text)
    category: Mapped[str | None] = mapped_column(String(240))
    vehicle_compatibility: Mapped[list[dict[str, Any]]] = mapped_column(JSON)
    technical_attributes: Mapped[dict[str, Any]] = mapped_column(JSON)
    unit: Mapped[str | None] = mapped_column(String(100))
    packaging: Mapped[str | None] = mapped_column(String(100))
    units_per_package: Mapped[Decimal | None] = mapped_column(Numeric(16, 6))
    alternate_codes: Mapped[list[str]] = mapped_column(JSON)
    cross_references: Mapped[list[dict[str, str]]] = mapped_column(JSON)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)


class ProductSearchKey(Base):
    __tablename__ = "product_search_keys"
    key: Mapped[str] = mapped_column(String(360), primary_key=True)
    product_id: Mapped[str] = mapped_column(ForeignKey("products.id"), primary_key=True)


class ProductMatch(Base):
    __tablename__ = "product_matches"
    __table_args__ = (UniqueConstraint("product_a_id", "product_b_id"),)
    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=new_id)
    product_a_id: Mapped[str] = mapped_column(ForeignKey("products.id"))
    product_b_id: Mapped[str] = mapped_column(ForeignKey("products.id"), index=True)
    assessment: Mapped[dict[str, Any]] = mapped_column(JSON)
    review: Mapped[dict[str, Any] | None] = mapped_column(JSON(none_as_null=True))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)


class Replenishment(Base):
    __tablename__ = "replenishments"
    id: Mapped[str] = mapped_column(String(32), primary_key=True)
    loja: Mapped[str] = mapped_column(String(150))
    lista: Mapped[str] = mapped_column(Text, deferred=True)
    status: Mapped[str] = mapped_column(String(24))
    versao: Mapped[int]
    criado_em: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)
    atualizado_em: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)


class ReplenishmentEvent(Base):
    __tablename__ = "replenishment_events"
    __table_args__ = (UniqueConstraint("reposicao_id", "versao"),)
    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=new_id)
    reposicao_id: Mapped[str] = mapped_column(ForeignKey("replenishments.id"))
    versao: Mapped[int]
    tipo: Mapped[str] = mapped_column(String(24))
    autor: Mapped[str] = mapped_column(String(150))
    origem: Mapped[str | None] = mapped_column(String(16))
    nota: Mapped[str | None] = mapped_column(Text)
    proposta_aprovada_id: Mapped[str | None] = mapped_column(ForeignKey("replenishment_events.id"))
    aprovacao: Mapped[dict[str, Any] | None] = mapped_column(JSON(none_as_null=True))
    proposta: Mapped[dict[str, Any] | None] = mapped_column(JSON(none_as_null=True), deferred=True)
    criado_em: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)


class ReplenishmentSource(Base):
    __tablename__ = "replenishment_sources"
    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=new_id)
    proposta_id: Mapped[str] = mapped_column(ForeignKey("replenishment_events.id"), index=True)
    fornecedor: Mapped[str] = mapped_column(String(150))
    arquivo_pdf: Mapped[str] = mapped_column(String(255))
    conteudo: Mapped[bytes] = mapped_column(LargeBinary, deferred=True)


class ReplenishmentSupplier(Base):
    __tablename__ = "replenishment_suppliers"
    cnpj: Mapped[str] = mapped_column(String(14), primary_key=True)
    nome: Mapped[str] = mapped_column(String(150))


class ReplenishmentSourceSupplier(Base):
    __tablename__ = "replenishment_source_suppliers"
    fonte_id: Mapped[str] = mapped_column(ForeignKey("replenishment_sources.id"), primary_key=True)
    fornecedor_cnpj: Mapped[str] = mapped_column(ForeignKey("replenishment_suppliers.cnpj"))


class QuotationRound(Base):
    __tablename__ = "quotation_rounds"
    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=new_id)
    reposicao_id: Mapped[str] = mapped_column(ForeignKey("replenishments.id"), index=True)
    prazo: Mapped[str] = mapped_column(String(40))
    condicoes: Mapped[str | None] = mapped_column(Text)
    resultado: Mapped[str | None] = mapped_column(String(24))
    motivo_encerramento: Mapped[str | None] = mapped_column(Text)
    proposta_id: Mapped[str | None] = mapped_column(ForeignKey("replenishment_events.id"), unique=True)
    criada_em: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)
    encerrada_em: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class QuotationRoundSupplier(Base):
    __tablename__ = "quotation_round_suppliers"
    rodada_id: Mapped[str] = mapped_column(ForeignKey("quotation_rounds.id"), primary_key=True)
    fornecedor_cnpj: Mapped[str] = mapped_column(ForeignKey("replenishment_suppliers.cnpj"), primary_key=True)
    fornecedor: Mapped[str] = mapped_column(String(150))
    enviada_em: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    respondida_em: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    resposta: Mapped[str | None] = mapped_column(String(16))
    nota: Mapped[str | None] = mapped_column(Text)


class QuotationRoundFile(Base):
    __tablename__ = "quotation_round_files"
    __table_args__ = (ForeignKeyConstraint(
        ["rodada_id", "fornecedor_cnpj"],
        ["quotation_round_suppliers.rodada_id", "quotation_round_suppliers.fornecedor_cnpj"],
    ),)
    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=new_id)
    rodada_id: Mapped[str] = mapped_column(String(32))
    fornecedor_cnpj: Mapped[str] = mapped_column(String(14))
    arquivo_pdf: Mapped[str] = mapped_column(String(255))
    tamanho: Mapped[int]
    linhas: Mapped[int]
    sha256: Mapped[str] = mapped_column(String(64))
    arquivada_em: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    evidencia: Mapped[dict[str, Any]] = mapped_column(JSON)
    extracao: Mapped[dict[str, Any]] = mapped_column(JSON, deferred=True)
    conteudo: Mapped[bytes] = mapped_column(LargeBinary, deferred=True)


class PurchaseCycle(Base):
    __tablename__ = "purchase_cycles"
    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=new_id)
    loja_id: Mapped[str] = mapped_column(String(40), index=True)
    chave: Mapped[str] = mapped_column(String(64), unique=True)
    resumo: Mapped[str] = mapped_column(String(64))
    leitura: Mapped[dict[str, Any]] = mapped_column(JSON)
    versao: Mapped[int]
    reposicao_id: Mapped[str | None] = mapped_column(ForeignKey("replenishments.id"), unique=True)
    rodada_id: Mapped[str | None] = mapped_column(ForeignKey("quotation_rounds.id"), unique=True)
    criado_em: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)


class CycleRevision(Base):
    __tablename__ = "cycle_revisions"
    ciclo_id: Mapped[str] = mapped_column(ForeignKey("purchase_cycles.id"), primary_key=True)
    versao: Mapped[int] = mapped_column(primary_key=True)
    autor: Mapped[str] = mapped_column(String(150))
    etapa: Mapped[str] = mapped_column(String(60))
    motivo: Mapped[str | None] = mapped_column(Text)
    estado: Mapped[dict[str, Any]] = mapped_column(JSON)
    criado_em: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)


class DailyPurchaseList(Base):
    __tablename__ = "daily_purchase_lists"
    loja_id: Mapped[str] = mapped_column(String(40), primary_key=True)
    ciclo_id: Mapped[str] = mapped_column(ForeignKey("purchase_cycles.id"))
    parametros: Mapped[dict[str, Any]] = mapped_column(JSON)
    atualizado_em: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class DemandJob(Base):
    __tablename__ = "demand_jobs"
    __table_args__ = (Index("ix_demand_jobs_store_actor_created", "loja_id", "autor", "criado_em"),)
    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=new_id)
    loja_id: Mapped[str] = mapped_column(String(40))
    autor: Mapped[str] = mapped_column(String(150))
    chave: Mapped[str] = mapped_column(String(64), unique=True)
    checksum: Mapped[str] = mapped_column(String(64))
    parametros: Mapped[dict[str, Any]] = mapped_column(JSON)
    status: Mapped[str] = mapped_column(String(16), index=True)
    resultado: Mapped[dict[str, Any] | None] = mapped_column(JSON(none_as_null=True))
    erro: Mapped[str | None] = mapped_column(Text)
    criado_em: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)
    lease: Mapped[str | None] = mapped_column(String(32))
    lease_ate: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class CycleSource(Base):
    __tablename__ = "cycle_sources"
    __table_args__ = (
        ForeignKeyConstraint(["rodada_id", "cnpj"],
                             ["quotation_round_suppliers.rodada_id", "quotation_round_suppliers.fornecedor_cnpj"]),
        UniqueConstraint("rodada_id", "cnpj", "resumo"),
    )
    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=new_id)
    rodada_id: Mapped[str] = mapped_column(String(32))
    cnpj: Mapped[str] = mapped_column(String(14))
    arquivo: Mapped[str] = mapped_column(String(255))
    resumo: Mapped[str] = mapped_column(String(64))
    canal: Mapped[str] = mapped_column(String(12))
    evidencia: Mapped[dict[str, Any]] = mapped_column(JSON, deferred=True)
    conteudo: Mapped[bytes] = mapped_column(LargeBinary, deferred=True)
    criado_em: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)


class CycleExport(Base):
    __tablename__ = "cycle_exports"
    proposta_id: Mapped[str] = mapped_column(ForeignKey("replenishment_events.id"), primary_key=True)
    destino: Mapped[str] = mapped_column(String(24), primary_key=True)
    aprovacao_id: Mapped[str] = mapped_column(ForeignKey("replenishment_events.id"))
    resumo: Mapped[str] = mapped_column(String(64))
    conteudo: Mapped[bytes] = mapped_column(LargeBinary, deferred=True)
    criado_em: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)


class StorePolicyVersion(Base):
    __tablename__ = "policy_versions"
    __table_args__ = (UniqueConstraint("loja_id", "versao"),)
    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=new_id)
    loja_id: Mapped[str] = mapped_column(String(40), index=True)
    versao: Mapped[int] = mapped_column(Integer)
    estado: Mapped[str] = mapped_column(String(20), index=True)
    parametros: Mapped[dict[str, Any]] = mapped_column(JSON)
    instrucao_origem: Mapped[str | None] = mapped_column(Text)
    autor: Mapped[str] = mapped_column(String(150))
    aprovador: Mapped[str | None] = mapped_column(String(150))
    resumo_sha256: Mapped[str] = mapped_column(String(64))
    vigente: Mapped[bool] = mapped_column(Boolean, default=False)
    criado_em: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)
    publicado_em: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class AgentProductLink(Base):
    __tablename__ = "agent_product_links"
    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=new_id)
    loja_id: Mapped[str] = mapped_column(String(40), index=True)
    sku_interno: Mapped[str] = mapped_column(String(120), index=True)
    fornecedor_cnpj: Mapped[str | None] = mapped_column(String(14), index=True)
    codigo_externo: Mapped[str | None] = mapped_column(String(120))
    marca: Mapped[str | None] = mapped_column(String(150))
    referencia: Mapped[str | None] = mapped_column(String(150))
    aplicacao: Mapped[str | None] = mapped_column(Text)
    unidade: Mapped[str | None] = mapped_column(String(40))
    embalagem: Mapped[int | None] = mapped_column(Integer)
    tipo_relacao: Mapped[str] = mapped_column(String(32))
    escopo: Mapped[str] = mapped_column(String(32), default="pontual")
    ciclo_id: Mapped[str | None] = mapped_column(String(32), index=True)
    evidencias: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    decisao_humana: Mapped[str | None] = mapped_column(String(40))
    motivo_rejeicao: Mapped[str | None] = mapped_column(Text)
    autor: Mapped[str] = mapped_column(String(150))
    origem: Mapped[str] = mapped_column(String(120))
    validade_ate: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    revogado_em: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    criado_em: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)


class SupplierMemory(Base):
    __tablename__ = "supplier_memories"
    __table_args__ = (UniqueConstraint("loja_id", "fornecedor_cnpj"),)
    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=new_id)
    loja_id: Mapped[str] = mapped_column(String(40), index=True)
    fornecedor_cnpj: Mapped[str] = mapped_column(String(14), index=True)
    fornecedor_nome: Mapped[str] = mapped_column(String(150))
    categorias: Mapped[list[str]] = mapped_column(JSON, default=list)
    condicoes_comerciais: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    minimo_centavos: Mapped[int | None] = mapped_column(Integer)
    prazo_medio_dias: Mapped[int | None] = mapped_column(Integer)
    condicao_frete: Mapped[str | None] = mapped_column(String(120))
    historico_respostas: Mapped[list[dict[str, Any]]] = mapped_column(JSON, default=list)
    desempenho: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    origem: Mapped[str] = mapped_column(String(120))
    escopo: Mapped[str] = mapped_column(String(32), default="loja")
    validade_ate: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    criado_em: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)
    atualizado_em: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now, onupdate=now)


class PurchaseMemory(Base):
    __tablename__ = "purchase_memories"
    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=new_id)
    loja_id: Mapped[str] = mapped_column(String(40), index=True)
    ciclo_id: Mapped[str | None] = mapped_column(String(32), index=True)
    sku_interno: Mapped[str] = mapped_column(String(120), index=True)
    fornecedor_cnpj: Mapped[str | None] = mapped_column(String(14), index=True)
    tipo_registro: Mapped[str] = mapped_column(String(32), index=True)
    quantidade: Mapped[int | None] = mapped_column(Integer)
    valor_unitario_centavos: Mapped[int | None] = mapped_column(Integer)
    valor_total_centavos: Mapped[int | None] = mapped_column(Integer)
    unidade: Mapped[str | None] = mapped_column(String(40))
    decisao_comprador: Mapped[str | None] = mapped_column(String(80))
    motivo_rejeicao: Mapped[str | None] = mapped_column(Text)
    detalhes: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    origem: Mapped[str] = mapped_column(String(120))
    escopo: Mapped[str] = mapped_column(String(32), default="loja")
    validade_ate: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    criado_em: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)


class AgentExecution(Base):
    __tablename__ = "agent_executions"
    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=new_id)
    chave_idempotencia: Mapped[str | None] = mapped_column(String(128), unique=True)
    loja_id: Mapped[str] = mapped_column(String(40), index=True)
    ciclo_id: Mapped[str | None] = mapped_column(String(32), index=True)
    agente_id: Mapped[str] = mapped_column(String(40), index=True)
    objetivo: Mapped[str] = mapped_column(Text)
    estado: Mapped[str] = mapped_column(String(32), index=True)
    modo_provedor: Mapped[str] = mapped_column(String(32))
    modelo: Mapped[str | None] = mapped_column(String(120))
    etapa_atual: Mapped[str | None] = mapped_column(String(120))
    parametros: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    ferramentas_executadas: Mapped[list[dict[str, Any]]] = mapped_column(JSON, default=list)
    evidencias_consultadas: Mapped[list[dict[str, Any]]] = mapped_column(JSON, default=list)
    resultado: Mapped[dict[str, Any] | None] = mapped_column(JSON(none_as_null=True))
    pendencias: Mapped[list[dict[str, Any]]] = mapped_column(JSON, default=list)
    motivo_interrupcao: Mapped[str | None] = mapped_column(Text)
    estado_retomada: Mapped[dict[str, Any] | None] = mapped_column(JSON(none_as_null=True))
    chamadas_modelo: Mapped[int] = mapped_column(Integer, default=0)
    chamadas_ferramentas: Mapped[int] = mapped_column(Integer, default=0)
    tokens_consumidos: Mapped[int] = mapped_column(Integer, default=0)
    custo_estimado_centavos: Mapped[int] = mapped_column(Integer, default=0)
    duracao_ms: Mapped[int] = mapped_column(Integer, default=0)
    tentativas_recuperacao: Mapped[int] = mapped_column(Integer, default=0)
    cancelada: Mapped[bool] = mapped_column(Boolean, default=False)
    autor: Mapped[str] = mapped_column(String(150))
    criado_em: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)
    atualizado_em: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now, onupdate=now)
    concluido_em: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class AgentExecutionEvent(Base):
    __tablename__ = "agent_execution_events"
    __table_args__ = (UniqueConstraint("execucao_id", "sequencia"),)
    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=new_id)
    execucao_id: Mapped[str] = mapped_column(ForeignKey("agent_executions.id"), index=True)
    sequencia: Mapped[int] = mapped_column(Integer)
    tipo: Mapped[str] = mapped_column(String(40))
    agente: Mapped[str] = mapped_column(String(40))
    mensagem: Mapped[str] = mapped_column(Text)
    dados: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    criado_em: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)

