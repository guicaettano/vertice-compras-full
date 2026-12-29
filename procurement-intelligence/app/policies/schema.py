"""Esquemas Pydantic de Agent Operating Procedures (políticas por loja)."""
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

StoreId = Literal["rr-motos", "rr-autopecas"]

ALLOWED_PRIORITY_LEVELS = ("ruptura", "abaixo_seguranca", "reposicao_normal", "oportunidade")


class StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class AgentPermissions(StrictModel):
    coordenador_ler_dados: bool = True
    estoque_criar_lista: bool = True
    cotacao_preparar_solicitacao: bool = True
    comprador_simular_proposta: bool = True
    # Restrições invioláveis no piloto: bloqueadas independentemente do prompt ou política.
    permitir_envio_externo: Literal[False] = False
    permitir_escrita_erp: Literal[False] = False
    permitir_autoaprovacao: Literal[False] = False


class AutonomyLimits(StrictModel):
    max_chamadas_modelo: int = Field(default=12, ge=1, le=50)
    max_chamadas_ferramentas: int = Field(default=24, ge=1, le=100)
    max_duracao_segundos: int = Field(default=90, ge=5, le=600)
    max_tentativas_recuperacao: int = Field(default=2, ge=0, le=5)
    max_tokens: int = Field(default=32_000, ge=1_000, le=200_000)
    max_custo_centavos: int = Field(default=500, ge=0, le=10_000)
    max_repeticoes_sem_progresso: int = Field(default=3, ge=1, le=10)


class StorePolicySchema(StrictModel):
    loja_id: StoreId
    cobertura_desejada_dias: int = Field(default=30, ge=1, le=365)
    estoque_seguranca_dias: int = Field(default=7, ge=0, le=180)
    janela_vendas_dias: Literal[30, 60, 90] = 30
    prazo_padrao_dias: int = Field(default=5, ge=0, le=180)
    orcamento_centavos: int | None = Field(default=None, ge=0, le=10**12)
    prioridades_reposicao: list[str] = Field(
        default_factory=lambda: list(ALLOWED_PRIORITY_LEVELS), min_length=1, max_length=10,
    )
    marcas_permitidas: list[str] = Field(default_factory=list, max_length=200)
    tolerancia_aumento_bps: int = Field(default=1000, ge=0, le=10_000)
    meta_fornecedores_por_item: int = Field(default=3, ge=1, le=10)
    permitir_compra_parcial: bool = False
    limite_excesso_embalagem_pct: int = Field(default=15, ge=0, le=100)
    revisar_excesso_embalagem: bool = True
    aceitar_troca_marca_automatica: Literal[False] = False
    permissoes_agentes: AgentPermissions = Field(default_factory=AgentPermissions)
    limites_autonomia: AutonomyLimits = Field(default_factory=AutonomyLimits)
    regras_categoria: dict[str, dict[str, Any]] = Field(default_factory=dict)
    regras_sku: dict[str, dict[str, Any]] = Field(default_factory=dict)

    @model_validator(mode="after")
    def validate_priorities(self) -> "StorePolicySchema":
        if len(set(self.prioridades_reposicao)) != len(self.prioridades_reposicao):
            raise ValueError("Prioridades de reposição não podem se repetir.")
        for item in self.prioridades_reposicao:
            if item not in ALLOWED_PRIORITY_LEVELS:
                raise ValueError(f"Prioridade desconhecida: {item}.")
        return self


class PolicyDraftInput(StrictModel):
    loja_id: StoreId
    autor: str = Field(min_length=1, max_length=150)
    instrucao: str | None = Field(default=None, max_length=2000)
    parametros: StorePolicySchema | None = None


class PolicySimulateInput(StrictModel):
    loja_id: StoreId
    autor: str = Field(min_length=1, max_length=150)
    instrucao: str | None = Field(default=None, max_length=2000)
    parametros: dict[str, Any] | None = None
    salvar_rascunho: bool = True
    leituras_exemplo: list[dict[str, Any]] | None = None


class PolicyPublishInput(StrictModel):
    aprovador: str = Field(min_length=1, max_length=150)
    confirmado: bool = True
    nota: str | None = Field(default=None, max_length=1000)
