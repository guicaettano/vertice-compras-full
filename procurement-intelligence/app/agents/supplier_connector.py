"""Contrato de leitura para conectores autorizados pela aplicação."""

from typing import Literal, Protocol

from pydantic import Field

from app.agents.schemas import StrictModel
from app.policies.schema import StoreId


PORTAL_STATUS_MESSAGES = {
    "conector_indisponivel": "Não há conector de leitura autorizado para esta consulta.",
    "sessao_indisponivel": "A sessão autorizada do comprador está indisponível.",
    "autenticacao_necessaria": "O comprador precisa autenticar a sessão do fornecedor.",
    "produto_ausente": "O fornecedor confirmou que o produto está ausente.",
    "sem_resultado": "A busca não retornou resultados verificáveis.",
    "saldo_indisponivel": "O fornecedor não comprovou o saldo disponível.",
    "consulta_incompleta": "A consulta retornou evidências incompletas.",
    "filial_divergente": "A filial retornada difere da filial autorizada.",
    "timeout": "O conector esgotou o tempo de consulta.",
}


class PortalOffer(StrictModel):
    sku_consultado: str = Field(min_length=1, max_length=160)
    codigo_fornecedor: str = Field(min_length=1, max_length=160)
    filial: str = Field(min_length=1, max_length=120)
    preco_centavos: int = Field(strict=True, gt=0, le=10**12)
    saldo: int | None = Field(default=None, strict=True, ge=0, le=10**9)


class PortalResult(StrictModel):
    status: Literal[
        "ok", "conector_indisponivel", "sessao_indisponivel", "autenticacao_necessaria",
        "produto_ausente", "sem_resultado", "saldo_indisponivel", "consulta_incompleta",
        "filial_divergente", "timeout",
    ]
    ofertas: list[PortalOffer] = Field(default_factory=list, max_length=200)


class SupplierConnector(Protocol):
    def query(self, *, loja_id: StoreId, fornecedor: str, skus: tuple[str, ...]) -> PortalResult: ...
