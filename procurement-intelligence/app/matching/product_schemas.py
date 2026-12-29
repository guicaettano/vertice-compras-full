"""Contratos do catálogo e da comparação de produtos."""
from datetime import datetime
from decimal import Decimal
from enum import StrEnum
from typing import Annotated, Any

from pydantic import BaseModel, Field, StringConstraints, model_validator

Code = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=100)]
Text = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=240)]
Description = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=2000)]


class MatchType(StrEnum):
    EXACT_MATCH = "EXACT_MATCH"
    EQUIVALENT = "EQUIVALENT"
    SIMILAR = "SIMILAR"
    NOT_MATCH = "NOT_MATCH"
    UNKNOWN = "UNKNOWN"


class Decision(StrEnum):
    AUTO_APPROVED = "AUTO_APPROVED"
    HUMAN_REVIEW = "HUMAN_REVIEW"
    NOT_APPROVED = "NOT_APPROVED"
    BLOCKED = "BLOCKED"
    HUMAN_CONFIRMED = "HUMAN_CONFIRMED"
    HUMAN_REJECTED = "HUMAN_REJECTED"
    HUMAN_SIMILAR = "HUMAN_SIMILAR"


class VehicleApplication(BaseModel):
    make: Text
    model: Text
    year_from: int = Field(ge=1900, le=2100)
    year_to: int = Field(ge=1900, le=2100)
    version: Text | None = None

    @model_validator(mode="after")
    def check_years(self) -> "VehicleApplication":
        if self.year_from > self.year_to:
            raise ValueError("O ano inicial da aplicação deve preceder o final.")
        return self


class CrossReference(BaseModel):
    manufacturer: Text
    code: Code


class ProductInput(BaseModel):
    supplier_id: Code
    supplier_sku: Code
    manufacturer: Text | None = None
    manufacturer_code: Code | None = None
    ean: str | None = Field(default=None, pattern=r"^(?:[0-9]{8}|[0-9]{12,14})$")
    description: Description
    category: Text | None = None
    vehicle_compatibility: list[VehicleApplication] = Field(default_factory=list, max_length=60)
    technical_attributes: dict[Code, str | int | Decimal | bool] = Field(default_factory=dict, max_length=40)
    unit: Code | None = None
    packaging: Code | None = None
    units_per_package: Decimal | None = Field(default=None, gt=0, max_digits=16, decimal_places=6)
    alternate_codes: list[Code] = Field(default_factory=list, max_length=25)
    cross_references: list[CrossReference] = Field(default_factory=list, max_length=25)


class ProductRecord(ProductInput):
    id: str
    normalized_description: str
    created_at: datetime


class QuoteProductInput(BaseModel):
    quote_item_id: Code


class CompareInput(BaseModel):
    product_a_id: Code
    product_b_id: Code


class SearchInput(BaseModel):
    product_id: Code
    limit: int = Field(default=20, ge=1, le=50)


class MatchAssessment(BaseModel):
    confidence_score: float = Field(ge=0, le=100)
    match_type: MatchType
    matching_evidence: dict[str, Any]
    conflicts: list[dict[str, Any]]
    decision: Decision


class ProductReview(BaseModel):
    match_type: MatchType
    reviewer: Text
    reason: Description

    @model_validator(mode="after")
    def check_decision(self) -> "ProductReview":
        if self.match_type == MatchType.UNKNOWN:
            raise ValueError("A revisão deve confirmar, rejeitar ou marcar o par como similar.")
        return self


class ProductMatchRecord(MatchAssessment, CompareInput):
    id: str
    created_at: datetime
    review: ProductReview | None = None


class SearchCandidate(MatchAssessment, CompareInput):
    match_id: str | None = None


class CategoryMetrics(BaseModel):
    labeled_pairs: int
    accuracy: float


class ProductMetrics(BaseModel):
    comparisons: int
    labeled_pairs: int
    precision: float | None
    recall: float | None
    f1_score: float | None
    false_positive_rate: float | None
    automatic_match_coverage: float | None
    accuracy_by_category: dict[str, CategoryMetrics]
    true_positives: int
    false_positives: int
    true_negatives: int
    false_negatives: int
