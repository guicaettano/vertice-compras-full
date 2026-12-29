"""Configuração do processo e dos arquivos locais."""
import json
import os
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, SecretStr, model_validator

from app.normalization.structured_attributes import normalize_synonym_config

ROOT = Path(__file__).resolve().parents[1]
OPENAI_URL = "https://api.openai.com/v1"
OPENAI_MODEL = "gpt-6.1-terra"


class ProductMatchPolicy(BaseModel):
    automatic_threshold: float = Field(default=98, ge=0, le=100)
    review_threshold: float = Field(default=90, ge=0, le=100)
    ean_weight: float = Field(default=100, ge=0, le=100)
    manufacturer_code_weight: float = Field(default=98, ge=0, le=100)
    cross_reference_weight: float = Field(default=90, ge=0, le=100)
    manufacturer_weight: float = Field(default=10, ge=0, le=100)
    lexical_weight: float = Field(default=45, ge=0, le=100)
    technical_weight: float = Field(default=35, ge=0, le=100)
    vehicle_weight: float = Field(default=25, ge=0, le=100)
    classifier_weight: float = Field(default=10, ge=0, le=100)
    semantic_weight: float = Field(default=10, ge=0, le=100)

    @model_validator(mode="after")
    def validate_thresholds(self) -> "ProductMatchPolicy":
        if self.review_threshold > self.automatic_threshold:
            raise ValueError("O limiar de revisão não pode superar o de automação.")
        return self


class Settings(BaseModel):
    model_config = ConfigDict(hide_input_in_errors=True)

    data_dir: Path = ROOT / "data"
    database_url: str | None = None
    cutoff: float = Field(default=70, ge=0, le=100)
    top_n: int = Field(default=20, gt=0)
    embeddings: bool = False
    embedding_model: str = "sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2"
    llm_url: str | None = None
    llm_model: str | None = None
    llm_provider: Literal["auto", "openai", "compatible", "deterministico"] = "auto"
    erp_supabase_url: str | None = None
    erp_supabase_public_key: str | None = Field(default=None, repr=False)
    erp_source_env_file: Path | None = None
    cci_connector_dir: Path | None = None
    cci_env_file: Path | None = None
    cci_node_executable: str = "node"
    tagplus_access_token: str | None = Field(default=None, repr=False)
    tagplus_token_expires_at: str | None = None
    tagplus_credential_source_env_file: Path | None = None
    demand_service_only: bool = False
    demand_service_token: SecretStr | None = None
    max_pdf_bytes: int = 25 * 1024 * 1024
    product_match_policy: ProductMatchPolicy = Field(default_factory=ProductMatchPolicy)
    product_attribute_synonyms: dict[str, dict[str, str]] = Field(default_factory=dict)

    @model_validator(mode="after")
    def validate_synonyms(self) -> "Settings":
        normalize_synonym_config(self.product_attribute_synonyms)
        return self

    @model_validator(mode="after")
    def validate_demand_service(self) -> "Settings":
        if self.demand_service_only or self.demand_service_token is not None:
            token = self.demand_service_token.get_secret_value() if self.demand_service_token else ""
            if not self.demand_service_only or len(token) < 32 or not all(
                character.isascii() and (character.isalnum() or character in "-_") for character in token
            ):
                raise ValueError("Configure o modo de serviço de demanda e um token Base64URL de pelo menos 32 caracteres.")
        return self

    @classmethod
    def from_env(cls) -> "Settings":
        """Carrega opções da API e do CLI."""
        values = {
            field: os.environ[f"PROCUREMENT_{field.upper()}"]
            for field in cls.model_fields if f"PROCUREMENT_{field.upper()}" in os.environ
        }
        for field in ("product_match_policy", "product_attribute_synonyms"):
            if field in values:
                values[field] = json.loads(values[field])
        local_erp = ROOT / ".erp-local.json"
        if local_erp.is_file():
            connection = json.loads(local_erp.read_text(encoding="utf-8"))
            for field in ("erp_supabase_url", "erp_supabase_public_key"):
                if connection.get(field):
                    values.setdefault(field, connection[field])
        if os.getenv("OPENAI_API_KEY", "").strip():
            values.setdefault("llm_url", OPENAI_URL)
            if values["llm_url"].rstrip("/") == OPENAI_URL:
                values.setdefault("llm_model", OPENAI_MODEL)
        return cls.model_validate(values)

    @property
    def db_url(self) -> str:
        return self.database_url or f"sqlite:///{(self.data_dir / 'procurement.db').as_posix()}"

    @property
    def model_path(self) -> Path:
        return self.data_dir / "models" / "matcher.json"

