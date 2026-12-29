"""Leitura do contrato de reposição V2 calculado pelo Estoque Operator."""
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Literal

import httpx
from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, StrictBool, ValidationError

from app.catalog.stock_erp import MAX_QUANTITY, ERPStore, ERPUnavailable, read_rows, source_timestamp

PLAN_FIELDS = ("version", "calculatedAt", "config", "main", "warnings", "gaps", "activeProducts", "zeroStockRatio")
PLAN_SELECT = ",".join(("store_id", "provider", "calculated_at", *(f"{field}:plan->{field}" for field in PLAN_FIELDS)))


class PlanConfig(BaseModel):
    model_config = ConfigDict(extra="allow")

    demandWindowDays: int = Field(gt=0)
    staleAfterHours: Decimal = Field(gt=0, le=24 * 365)
    zeroStockWarningRatio: Decimal = Field(ge=0, le=1)


class PlanMember(BaseModel):
    productId: str
    externalId: str
    description: str
    brand: str | None
    sales: Decimal


class Recommendation(BaseModel):
    groupKey: str
    productId: str
    externalId: str
    description: str
    members: list[PlanMember] = Field(min_length=1)
    abc: Literal["A", "B", "C", "UNKNOWN"]
    replenishmentClass: Literal["ALWAYS", "CAUTIOUS", "ON_DEMAND"]
    status: Literal["CRITICAL", "LOW", "OK"]
    inMain: StrictBool
    needsReview: StrictBool
    reviewReasons: list[str]
    reason: str
    brand: str | None
    stock: Decimal | None
    sales30d: Decimal = Field(ge=0)
    dailyAverage: Decimal = Field(ge=0)
    coverageDays: Decimal | None = Field(ge=0)
    distinctSales: int | None = Field(default=None, ge=0)
    leadTimeDays: Decimal | None = Field(default=None, gt=0)
    safetyStock: Decimal | None = Field(default=None, ge=0)
    reorderPoint: Decimal | None = Field(default=None, ge=0)
    openOrders: Decimal | None
    targetStock: Decimal = Field(ge=0, le=MAX_QUANTITY)
    suggestedQuantity: int = Field(strict=True, gt=0, le=MAX_QUANTITY)
    uncappedQuantity: int = Field(strict=True, gt=0, le=MAX_QUANTITY)


class RestockPlan(BaseModel):
    version: Literal[2]
    calculatedAt: AwareDatetime
    config: PlanConfig
    main: list[Recommendation] = Field(max_length=20_000)
    warnings: list[str]
    gaps: list[str]
    activeProducts: int = Field(ge=0)
    zeroStockRatio: Decimal = Field(ge=0, le=1)


def read_restock_plan(client: httpx.Client, store: ERPStore, store_id: str) -> RestockPlan:
    try:
        rows, total = read_rows(client, "restock_plans", {
            "select": PLAN_SELECT,
            "store_id": f"eq.{store_id}", "provider": f"eq.{store.provider}", "limit": 2,
        }, count=True)
    except ERPUnavailable:
        raise ERPUnavailable("O plano de reposição não pôde ser lido no Estoque Operator.") from None
    if total == 0 and not rows:
        raise ERPUnavailable("Esta loja ainda não tem plano de reposição. Recalcule no Estoque Operator.")
    if total != 1 or len(rows) != 1 or (rows[0].get("store_id"), rows[0].get("provider")) != (store_id, store.provider):
        raise ERPUnavailable("O plano de reposição não corresponde à loja e ao ERP selecionados.")
    try:
        plan = RestockPlan.model_validate(rows[0])
    except ValidationError:
        raise ERPUnavailable("O plano de reposição está inválido. Recalcule no Estoque Operator.") from None
    now = datetime.now(UTC)
    if source_timestamp(rows[0].get("calculated_at")) != plan.calculatedAt or plan.calculatedAt > now:
        raise ERPUnavailable("A data do plano de reposição não pôde ser confirmada. Recalcule no Estoque Operator.")
    if plan.calculatedAt < now - plan_age_limit(plan):
        raise ERPUnavailable("O plano de reposição está desatualizado. Recalcule no Estoque Operator.")
    return plan


def plan_age_limit(plan: RestockPlan) -> timedelta:
    return timedelta(hours=float(plan.config.staleAfterHours))
