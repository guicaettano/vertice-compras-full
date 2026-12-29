"""Esquemas estruturados de entrada, saída e ferramentas dos agentes de compras."""
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from app.policies.schema import AutonomyLimits, StoreId

AgentId = Literal["coordenador", "estoque", "cotacao", "comprador"]
ProviderMode = Literal["openai", "compatible", "simulado", "deterministico"]
ExecutionState = Literal[
    "pendente",
    "executando",
    "aguardando_decisao",
    "concluida",
    "parcial",
    "interrompida",
    "cancelada",
    "falhou",
]


class StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class InventoryReport(StrictModel):
    loja: str
    periodo_analisado: str
    produtos_analisados: int = Field(ge=0)
    produtos_em_ruptura: list[dict[str, Any]] = Field(default_factory=list)
    produtos_em_risco: list[dict[str, Any]] = Field(default_factory=list)
    produtos_com_excesso: list[dict[str, Any]] = Field(default_factory=list)
    quantidades_sugeridas: list[dict[str, Any]] = Field(default_factory=list)
    necessidades_priorizadas: list[dict[str, Any]] = Field(default_factory=list)
    valor_estimado_centavos: int | None = None
    ciclo_id: str | None = None
    evidencias: list[str] = Field(default_factory=list)
    pendencias: list[dict[str, Any]] = Field(default_factory=list)
    proximas_acoes: list[str] = Field(default_factory=list)


class SourcingReport(StrictModel):
    loja: str
    ciclo_id: str | None = None
    fornecedores_consultados: list[dict[str, Any]] = Field(default_factory=list)
    ofertas_elegiveis: list[dict[str, Any]] = Field(default_factory=list)
    ofertas_em_revisao: list[dict[str, Any]] = Field(default_factory=list)
    itens_oferta_unica: list[str] = Field(default_factory=list)
    itens_sem_oferta: list[str] = Field(default_factory=list)
    rascunhos_solicitacao: list[dict[str, Any]] = Field(default_factory=list)
    evidencias: list[str] = Field(default_factory=list)
    pendencias: list[dict[str, Any]] = Field(default_factory=list)
    proximas_acoes: list[str] = Field(default_factory=list)


class PurchasingReport(StrictModel):
    loja: str
    ciclo_id: str | None = None
    cenario_recomendado: dict[str, Any] | None = None
    justificativa_comercial: str = ""
    alternativas: list[dict[str, Any]] = Field(default_factory=list)
    custo_total_conhecido_centavos: int | None = None
    custos_pendentes: list[str] = Field(default_factory=list)
    economia_estimada_centavos: int | None = None
    produtos_atendidos: int = Field(default=0, ge=0)
    produtos_nao_atendidos: list[dict[str, Any]] = Field(default_factory=list)
    pedidos_por_fornecedor: list[dict[str, Any]] = Field(default_factory=list)
    decisoes_aguardando_aprovacao: list[dict[str, Any]] = Field(default_factory=list)
    evidencias: list[str] = Field(default_factory=list)
    pendencias: list[dict[str, Any]] = Field(default_factory=list)


class CoordinatorReport(StrictModel):
    objetivo_interpretado: str
    loja_id: StoreId
    ciclo_id: str | None = None
    parametros_utilizados: dict[str, Any] = Field(default_factory=dict)
    etapa_atual: str
    agentes_acionados: list[str] = Field(default_factory=list)
    ferramentas_executadas: list[str] = Field(default_factory=list)
    resumo_execucao: str
    inventario: InventoryReport | None = None
    cotacao: SourcingReport | None = None
    compras: PurchasingReport | None = None
    pendencias: list[dict[str, Any]] = Field(default_factory=list)
    proximas_acoes: list[str] = Field(default_factory=list)
    precisa_decisao_humana: bool = False
    motivo_interrupcao: str | None = None


class AgentExecutionRequest(StrictModel):
    loja_id: StoreId
    objetivo: str = Field(min_length=3, max_length=2000)
    autor: str = Field(default="Comprador", min_length=1, max_length=150)
    ciclo_id: str | None = Field(default=None, min_length=32, max_length=32)
    parametros: dict[str, Any] = Field(default_factory=dict)
    limites: AutonomyLimits | None = None
    idempotency_key: str | None = Field(default=None, max_length=128)


class AssistantRequest(StrictModel):
    objetivo: str = Field(min_length=3, max_length=2000)
    loja_id: StoreId | None = None
    autor: str = Field(default="Comprador", min_length=1, max_length=150)
    ciclo_id: str | None = Field(default=None, min_length=32, max_length=32)
    parametros: dict[str, Any] = Field(default_factory=dict)
    limites: AutonomyLimits | None = None
    idempotency_key: str | None = Field(default=None, max_length=128)


class ResumeExecutionRequest(StrictModel):
    autor: str = Field(default="Comprador", min_length=1, max_length=150)
    nota: str | None = Field(default=None, max_length=500)
