"""AnalyzeDemand, GeneratePurchaseList e ImportPurchaseList sobre o motor de cobertura existente."""
from collections import Counter
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta
from decimal import Decimal
from hashlib import sha256
from math import ceil
from typing import Any, Literal
from zoneinfo import ZoneInfo

from pydantic import Field, model_validator
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.catalog.direct_erp import configured_tagplus_token, read_direct
from app.catalog.monthly_erp import (
    CATALOG_FIELDS, MonthWindow, cci_sales, current_catalog, month_window, tagplus_client, tagplus_sales, tagplus_token,
)
from app.catalog.restock_erp import Recommendation, RestockPlan, plan_age_limit, read_restock_plan
from app.catalog.stock_erp import (
    ERPStore, ERPUnavailable, STALE_AFTER, STORES, TAGPLUS_CODE_FIELDS, canonical_unit, catalog_cost, catalog_sku, catalog_unit,
    decimal_value, quantity, resolve_store, source_client, source_text, source_timestamp,
)
from app.config import Settings
from app.ingestion.stock_tables import read_table
from app.models.entities import CycleRevision
from app.normalization.price_parser import parse_price
from app.planning.demand import Policy, coverage
from app.pricing.monthly_agent import MonthlyRun, aggregate_sales
from app.pricing.stock_matching import valid_gtin
from app.pricing.stock_replenishment import quantity as table_quantity, required_text
from app.workflows.purchase_cycle import (
    CycleInput, Line, check_restock_validity, create_cycle, current, digest, find_cycle_for_key, line_state, save,
)
from .presentation import classify_line, enrich_cycle

BAHIA = ZoneInfo("America/Bahia")
MANAGED_ERP_MODES = {"erp_direto", "erp_automatico"}


class DemandItem(Line):
    vendas: int | None = Field(default=None, ge=0)
    devolucoes: int = Field(default=0, ge=0)
    dias_observados: int | None = Field(default=None, ge=0, le=365)
    categoria: str | None = Field(default=None, max_length=160)
    simulacao: None = None
    dados_pendentes: str | None = None
    unidade_demanda_nao_validada: bool = False
    adaptativa: dict | None = Field(default=None, exclude=True)


class AnalyzeDemandInput(CycleInput):
    modo: Literal["cobertura", "manual", "arquivo", "erp", "mensal", "plano_estoque",
                  "erp_direto", "erp_automatico"] = "cobertura"
    janela_dias: Literal[30, 60, 90, 365] = 30
    cobertura_dias: int = Field(default=30, ge=1, le=365)
    prazo_dias: int = Field(default=0, ge=0, le=180)
    seguranca_dias: int = Field(default=0, ge=0, le=180)
    mes: str | None = Field(default=None, pattern=r"^\d{4}-\d{2}$")
    priorizar_rupturas: bool = True
    categoria: str | None = None
    marca: str | None = None
    demonstracao: bool = False
    linhas: list[DemandItem] = Field(default_factory=list, max_length=20_000)

    @model_validator(mode="after")
    def validate_adaptive(self):
        if self.janela_dias == 365 and (self.modo != "erp_automatico" or self.mes):
            raise ValueError("A análise adaptativa exige leitura automática do ERP sem filtro de mês.")
        if any(item.adaptativa is not None for item in self.linhas):
            raise ValueError("O histórico adaptativo deve vir do ERP.")
        return self


@dataclass
class RestockDemand:
    lines: list[Line]
    details: dict[str, dict[str, Any]]
    provenance: dict[str, Any]
    warnings: list[str]

    @property
    def has_recommendations(self) -> bool:
        return bool(self.lines or self.provenance["sugestoes_omitidas"])

    def checksum(self):
        return digest([self.provenance, self.warnings, [
            [line.model_dump(mode="json"), self.details[line.sku]] for line in self.lines
        ]])


def has_direct_configuration(settings: Settings, store: ERPStore) -> bool:
    if store.provider == "cci":
        return bool(settings.cci_connector_dir and settings.cci_env_file)
    return bool((settings.tagplus_access_token or "").strip() or settings.tagplus_credential_source_env_file)


def adaptive_history(records: list[dict], end: datetime) -> dict:
    """Use apenas movimentos líquidos já validados e deduplicados pelo agregador do ERP."""
    sales = Counter()
    days = set()
    for record in records:
        if record["status"] != "incluida":
            continue
        sold = datetime.fromisoformat(record["vendido_em"]).astimezone(BAHIA)
        age = (end.date() - sold.date()).days
        quantity = record["quantidade"] - (record["quantidade_devolvida"] or 0)
        for window in (30, 90, 180, 365):
            if 1 <= age <= window:
                sales[window] += quantity
        if 1 <= age <= 90:
            days.add(sold.date())
    # Limiares experimentais por frequência, evitando classificar uma venda em lote como alto giro.
    window, turnover = (90, "alto") if len(days) >= 12 else (180, "medio") if len(days) >= 3 else (365, "baixo")
    return {
        "janela_dias": window, "giro": turnover, "dias_com_vendas_90": len(days),
        "pesos": [0.4, 0.35, 0.25] if window == 180 else None,
        **{f"vendas_{days}": sales[days] for days in (30, 90, 180, 365)},
    }


def read_erp(payload: AnalyzeDemandInput, settings: Settings) -> tuple[list[DemandItem], dict, list[str]]:
    if payload.categoria or payload.marca:
        raise ValueError("O catálogo desta fonte não fornece filtros de categoria ou marca.")
    store = STORES[payload.loja_id]
    now = datetime.now(UTC)
    end = datetime.combine(now.astimezone(BAHIA).date(), time.min, tzinfo=BAHIA)
    window = month_window(payload.mes, now) if payload.mes else MonthWindow(
        f"ultimos-{payload.janela_dias}-dias", end - timedelta(days=payload.janela_dias), end, False,
    )
    if window.partial:
        # Não extrapola o dia ainda em andamento.
        window = MonthWindow(window.month, window.start, end, True)
    observed = (window.end.date() - window.start.date()).days
    automatic = payload.modo == "erp_automatico"
    use_synchronized = (automatic and bool(settings.erp_source_env_file)
                        and (store.provider == "tagplus" or not has_direct_configuration(settings, store)))
    tagplus_sync = use_synchronized and store.provider == "tagplus"
    direct = payload.modo in MANAGED_ERP_MODES and not use_synchronized
    if direct:
        catalog, movements = read_direct(settings, store, window, now)
    else:
        with source_client(settings.erp_source_env_file) as client:
            store_id = resolve_store(client, store)
            if not store_id:
                raise ERPUnavailable("A loja ainda não possui vínculo único no Estoque Operator.")
            catalog = (current_catalog(client, store, store_id, fields=f"{CATALOG_FIELDS},ativo:raw_data->ativo")
                       if tagplus_sync else current_catalog(client, store, store_id))
            if store.provider == "cci":
                movements = list(cci_sales(client, store_id, window)) if observed else []
            elif observed:
                credential_file = settings.tagplus_credential_source_env_file
                if tagplus_sync and (settings.tagplus_access_token or
                                     credential_file is not None and credential_file != settings.erp_source_env_file):
                    token = configured_tagplus_token(settings, store, now, expected_store_id=store_id)
                else:
                    token = tagplus_token(client, store_id, now)
                with tagplus_client() as tagplus:
                    movements = tagplus_sales(tagplus, token, window)
            else:
                movements = []
    run = MonthlyRun(store, window)
    totals, blocked, _, _ = aggregate_sales(run, movements, allow_unverified_units=automatic)
    unidentified = run.unidentified_sale_occurrences
    if unidentified and not automatic:
        raise ERPUnavailable("Há vendas sem produto identificável. Confira os dados de vendas no ERP.")
    items, warnings, timestamps, seen = [], [], [], set()
    source_warnings = []
    if tagplus_sync:
        source_warnings.append("O catálogo vem do Estoque Operator e as vendas são consultadas no TagPlus.")
    elif use_synchronized:
        source_warnings.append("O conector direto não está configurado. A análise usa o Estoque Operator.")
    if unidentified:
        source_warnings.append(
            f"Lista preliminar com {unidentified} ocorrência(s) de venda sem produto identificado. "
            "Corrija a identificação no ERP e refaça a análise antes de exportar ou iniciar a cotação."
        )
    if run.non_product_discounts:
        source_warnings.append(f"{run.non_product_discounts} linha(s) de desconto total sem produto excluída(s) da demanda.")
    tagplus_aliases = Counter()
    if (direct or tagplus_sync) and store.provider == "tagplus":
        for product in catalog.values():
            tagplus_aliases.update({
                code for field in TAGPLUS_CODE_FIELDS if (code := source_text(product.get(field), 120))
            })
    for external_id, data in catalog.items():
        unit = catalog_unit(data, store.provider)
        stock = quantity(data.get("stock"))
        description = source_text(data.get("description"), 1000)
        try:
            sku = catalog_sku(data, store.provider)
        except ValueError:
            sku = None
        try:
            reference_cost = catalog_cost(data.get("cost_price"))
        except ValueError:
            reference_cost = None
        synced = source_timestamp(data.get("synced_at"))
        if not sku or not description:
            warnings.append(f"Cadastro {external_id} sem SKU ou descrição verificável.")
            continue
        if tagplus_aliases[sku] > 1:
            warnings.append(f"Cadastro {external_id} com código comercial compartilhado no ERP.")
            continue
        if sku in seen:
            raise ERPUnavailable("O catálogo contém SKUs duplicados. Confira os cadastros no ERP.")
        seen.add(sku)
        by_unit, _, records = totals.get(external_id, ({}, None, []))
        issue = None
        same_unit = unit is not None and set(by_unit) == {unit}
        sales = sum(by_unit.values()) if automatic else by_unit.get(unit, 0)
        if (direct or tagplus_sync) and data.get("ativo") in (False, 0, "0"):
            issue = "Cadastro inativo no ERP."
        elif stock is None or synced is None or (unit is None and not automatic):
            issue = ("Confirme quantidade de estoque e data de sincronização no ERP." if automatic else
                     "Confirme unidade, quantidade de estoque e data de sincronização no ERP.")
        elif synced < now - STALE_AFTER:
            issue = "Sincronização do estoque desatualizada. Atualize a loja no Estoque Operator."
        elif external_id in blocked or (not automatic and by_unit and not same_unit) or (
            payload.janela_dias == 365 and len(by_unit) > 1
        ):
            issue = "Vendas inconsistentes ou em unidade diferente da unidade do estoque."
        elif not sales:
            issue = "Sem vendas líquidas e sem histórico de disponibilidade para confirmar o giro."
        if synced:
            timestamps.append(synced)
        ean = source_text(data.get("ean"), 14) if direct else None
        history = None
        if payload.janela_dias == 365 and not issue:
            history = adaptive_history(records, window.end)
            sales = history[f"vendas_{history['janela_dias']}"]
        items.append(DemandItem(
            sku=sku, descricao=description, unidade=unit or "?", saldo=stock or 0, alvo=0,
            origem=f"{'erp-direto' if direct else 'erp'}:{store.provider}:{external_id}", vendas=None if issue else int(sales),
            dias_observados=history["janela_dias"] if history else observed, custo_referencia=reference_cost,
            adaptativa=history,
            ean=ean if ean and valid_gtin(ean) else None,
            referencia=source_text(data.get("reference"), 150) if direct else None,
            dados_pendentes=issue, unidade_demanda_nao_validada=bool(automatic and sales and not same_unit),
        ))
    if any(item.unidade_demanda_nao_validada and not item.dados_pendentes for item in items):
        source_warnings.append("A demanda inclui quantidades estimadas sem unidade validada. Confira a unidade antes de cotar.")
    if payload.janela_dias == 365:
        source_warnings.append(
            "Giro experimental por dias com vendas nos últimos 90 dias. A janela consultada de 365 dias "
            "não comprova a disponibilidade do produto nem a existência de histórico completo."
        )
    return items, {
        "origem": f"{'erp-direto' if direct else 'estoque-operator'}:{store.provider}",
        "vendas": "liquidas_apos_devolucoes_vinculadas",
        **({"origem_vendas": "erp-direto:tagplus"} if tagplus_sync else {}),
        "inicio": window.start.isoformat(), "fim_exclusivo": window.end.isoformat(),
        "data_corte": window.end.date().isoformat(), "dias_observados": observed,
        "ultima_sincronizacao": max(timestamps).isoformat() if timestamps else None,
        **({"vendas_sem_produto_identificado": unidentified} if unidentified else {}),
        **({"linhas_desconto_excluidas": run.non_product_discounts} if run.non_product_discounts else {}),
    }, [*source_warnings, "O giro usa dias completos da janela. O ERP consultado não fornece histórico diário de disponibilidade.",
        *warnings[:20], *([f"{len(warnings)} cadastros não puderam ser analisados."] if warnings else [])]


def demand_policy(payload: AnalyzeDemandInput, observed: int) -> Policy:
    return Policy(
        janela_base_dias=observed if payload.janela_dias == 365 else max(payload.janela_dias, 60 if observed > 30 else 30),
        prazo_dias=payload.prazo_dias,
        cobertura_dias=payload.cobertura_dias,
        seguranca_dias=payload.seguranca_dias,
        minimo_dias_observados=1,
    )


def simulate_product(item: DemandItem, payload: AnalyzeDemandInput, cut: date) -> dict[str, Any]:
    observed = item.dias_observados if item.dias_observados is not None else payload.janela_dias
    policy = demand_policy(payload, observed)
    snapshot = {
        "sku": item.sku,
        "unidade": item.unidade,
        "data_corte": cut.isoformat(),
        "saldo": item.saldo,
        "tipo_saldo": "disponivel",
        "reservas": 0,
        "entradas": [],
        "janelas": [{
            "dias": policy.janela_base_dias,
            "vendas": item.vendas,
            "devolucoes": item.devolucoes,
            "dias_observados": observed,
            "completa": True,
            "unidade": item.unidade,
        }],
    }
    if item.adaptativa and observed == 180:
        snapshot["janelas"] = [
            {**snapshot["janelas"][0], "dias": period, "dias_observados": period,
             "vendas": item.adaptativa[f"vendas_{period}"]}
            for period in (30, 90, 180)
        ]
    result = coverage(snapshot, policy)
    if item.adaptativa:
        result["adaptativa"] = item.adaptativa
    result["aviso_transito"] = (
        "Pedidos em trânsito do ERP não foram comprovados. Confira manualmente antes de fechar a compra."
    )
    return {"leitura": snapshot, "politica": policy.model_dump(), "resultado": result}


def _priority(code: str, priorizar: bool) -> int:
    order = {
        "em_ruptura": 1 if priorizar else 2,
        "risco_de_ruptura": 2,
        "reposicao_necessaria": 3,
        "dados_insuficientes": 4,
        "estoque_saudavel": 5,
        "estoque_excessivo": 5,
    }
    return order.get(code, 3)


def _line_payload(row: dict[str, Any], *, coverage_mode: bool) -> Line:
    base = {
        "sku": row["sku"], "descricao": row["descricao"], "unidade": row["unidade"],
        "saldo": row["saldo"], "alvo": row["alvo"], "entrada_elegivel": row["entrada_elegivel"],
        "origem": row["origem"], "prioridade": row["prioridade"],
        "custo_referencia": row.get("custo_referencia"), "marca": row.get("marca"),
        "referencia": row.get("referencia"), "ean": row.get("ean"), "aplicacao": row.get("aplicacao"),
    }
    if coverage_mode:
        return Line.model_validate({**base, "simulacao": row["simulacao"]})
    return Line.model_validate({**base, "quantidade": row["quantidade"]})


def demand_request_checksum(payload):
    return digest(["analisar", payload.model_dump(mode="json", exclude_unset=payload.modo in MANAGED_ERP_MODES)])


def load_restock_demand(payload: AnalyzeDemandInput, settings: Settings) -> RestockDemand:
    if payload.demonstracao or payload.linhas or payload.mes or payload.categoria or payload.marca:
        raise ValueError("O plano do Estoque Operator usa a última análise da loja sem filtros por mês, marca ou categoria.")
    store = STORES[payload.loja_id]
    with source_client(settings.erp_source_env_file) as client:
        store_id = resolve_store(client, store)
        if not store_id:
            raise ERPUnavailable("A loja ainda não possui vínculo único no Estoque Operator.")
        plan = read_restock_plan(client, store, store_id)
        catalog = current_catalog(client, store, store_id, fields=f"{CATALOG_FIELDS},ativo:raw_data->ativo") if plan.main else {}
    return prepare_restock_demand(plan, catalog, store, store_id, datetime.now(UTC), payload.priorizar_rupturas)


def restock_line(row: Recommendation, product: dict, sku: str, store: ERPStore, plan: RestockPlan,
                 now: datetime, priorizar_rupturas: bool):
    unit = catalog_unit(product, store.provider)
    catalog_description = source_text(product.get("description"), 1000)
    description = catalog_description or source_text(row.description, 1000)
    if not description:
        raise ValueError("descrição sem confirmação no catálogo")
    try:
        cost = catalog_cost(product.get("cost_price"))
        cost_state = "confirmado" if cost else "ausente"
    except ValueError:
        cost = None
        cost_state = "invalido"
    synced = source_timestamp(product.get("synced_at"))
    stock = quantity(product.get("stock"))
    pending = list(row.reviewReasons)
    if row.needsReview and not pending:
        pending.append("O Estoque Operator sinalizou a sugestão para revisão.")
    if len(row.members) != 1:
        pending.append("Sugestão agregada para vários cadastros. Confira a aplicação, o SKU e a quantidade de compra.")
    if not row.inMain or row.replenishmentClass == "ON_DEMAND":
        pending.append("A peça requer confirmação de demanda antes de cotar.")
    if stock is None or row.stock != stock or source_text(row.description, 1000) != catalog_description or not catalog_description:
        pending.append("O saldo ou a descrição do cadastro não corresponde ao plano. Confira o ERP.")
    if product.get("ativo") in (False, 0, "0"):
        pending.append("Cadastro inativo no ERP. Confira a peça antes de cotar.")
    parts = row.groupKey.rsplit("|", 2)
    if not unit:
        pending.append("Unidade de compra ausente no catálogo sincronizado. Corrija o cadastro no ERP.")
    elif len(parts) != 3 or canonical_unit(parts[1]) != unit:
        pending.append("A unidade do plano não corresponde à unidade do catálogo. Confira o ERP.")
    if synced is None or synced > now or synced < now - plan_age_limit(plan):
        pending.append("Sincronização do estoque ausente ou desatualizada. Atualize a loja no Estoque Operator.")
    if stock == 0 and plan.zeroStockRatio > plan.config.zeroStockWarningRatio:
        pending.append("Há muitos saldos zerados na loja. Confirme este saldo antes de cotar.")
    suggested = 0 if pending else row.suggestedQuantity
    status = "dados_insuficientes" if pending else (
        "em_ruptura" if stock == 0 else "risco_de_ruptura" if row.status == "CRITICAL" else "reposicao_necessaria"
    )
    line = Line(
        sku=sku, descricao=description, unidade=unit or "?", saldo=stock or 0, alvo=ceil(row.targetStock),
        quantidade=suggested, origem=f"estoque-operator:{store.provider}:{row.externalId}",
        prioridade=_priority(status, priorizar_rupturas), custo_referencia=cost,
        marca=source_text(row.brand, 150),
    )
    raw_balance = decimal_value(product.get("stock"))
    evidence = {
        **row.model_dump(mode="json"), "saldo_catalogo": str(raw_balance) if raw_balance is not None else None,
        "sincronizado_em": synced.isoformat() if synced else None, "pendencias": pending,
        "estado_custo_catalogo": cost_state,
    }
    fields = {
        "situacao": status, "motivo_sugestao": " ".join(pending) if pending else row.reason,
        "quantidade_sugerida": suggested, "evidencia_plano": evidence, "bloqueio_plano": bool(pending),
        "vendas_periodo": float(row.sales30d), "consumo_medio": float(row.dailyAverage),
        "dias_cobertura": round(float(row.coverageDays), 1) if row.coverageDays is not None else None,
    }
    return line, fields, synced


def prepare_restock_demand(plan, catalog, store, store_id, now, priorizar_rupturas) -> RestockDemand:
    skus, counts, omitted = {}, Counter(), Counter()
    for external_id, product in catalog.items():
        if store.provider == "tagplus":
            aliases = {source_text(product.get(field), 120) for field in TAGPLUS_CODE_FIELDS}
            counts.update(aliases - {None})
        try:
            sku = catalog_sku(product, store.provider)
        except ValueError:
            continue
        if sku:
            skus[external_id] = sku
            if store.provider == "cci":
                counts[sku] += 1
    recommendations = Counter(row.externalId for row in plan.main)
    lines, extras, sync_dates, valid_until = [], {}, [], plan.calculatedAt + plan_age_limit(plan)
    for row in plan.main:
        sku, product = skus.get(row.externalId), catalog.get(row.externalId)
        if not sku or not product or product.get("id") != row.productId or not source_text(row.externalId, 120):
            omitted["vínculo ou código comercial ausente no catálogo"] += 1
            continue
        if counts[sku] != 1 or recommendations[row.externalId] != 1:
            omitted["SKU ou recomendação duplicada"] += 1
            continue
        if not any((member.productId, member.externalId) == (row.productId, row.externalId) for member in row.members):
            omitted["produto indicado não pertence ao grupo do plano"] += 1
            continue
        try:
            line, fields, synced = restock_line(row, product, sku, store, plan, now, priorizar_rupturas)
        except ValueError:
            omitted["cadastro sem descrição verificável"] += 1
            continue
        lines.append(line)
        extras[sku] = fields
        if synced:
            sync_dates.append(synced)
            if line.quantidade:
                valid_until = min(valid_until, synced + plan_age_limit(plan))
    warnings = [*plan.warnings, *plan.gaps]
    warnings.extend(f"{count} sugestão(ões) exige(m) conferência no Estoque Operator por {reason}."
                    for reason, count in omitted.items())
    provenance = {
        "origem": f"estoque-operator:{store.provider}", "loja_erp_id": store_id, "provider": store.provider,
        "versao_plano": plan.version, "calculado_em": plan.calculatedAt.isoformat(),
        "valido_ate": valid_until.isoformat(),
        "ultima_sincronizacao": max(sync_dates).isoformat() if sync_dates else None,
        "configuracao_plano": plan.config.model_dump(mode="json"),
        "produtos_ativos": plan.activeProducts, "sugestoes_plano": len(plan.main),
        "sugestoes_omitidas": sum(omitted.values()),
    }
    return RestockDemand(lines, extras, provenance, warnings)


def create_restock_demand(session, payload, key, prepared: RestockDemand, *, request_checksum=None):
    checksum = request_checksum or demand_request_checksum(payload)
    existing = find_cycle_for_key(session, payload.loja_id, key, checksum)
    if existing:
        return enrich_cycle(session, existing)
    reading = CycleInput(
        loja_id=payload.loja_id, autor=payload.autor, modo="erp", orcamento=payload.orcamento,
        permitir_compra_parcial=payload.permitir_compra_parcial, linhas=prepared.lines,
    )
    state = {
        "proveniencia": {**prepared.provenance, "plano_sha256": prepared.checksum()},
        "modo_analise": "plano_estoque", "avisos": list(dict.fromkeys(prepared.warnings)),
        "linhas": [{**line_state(line), **prepared.details[line.sku], "excluida": False} for line in prepared.lines],
    }
    check_restock_validity(state)
    cycle = create_cycle(session, reading, key, request_checksum=checksum, extras=state)
    return enrich_cycle(session, cycle)


def analyze_demand(
    session: Session, payload: AnalyzeDemandInput, key: str, *,
    source_items: list[DemandItem] | None = None, provenance: dict | None = None,
    source_warnings: list[str] | None = None, request_checksum: str | None = None,
    refresh_cycle=None,
) -> dict[str, Any]:
    checksum = request_checksum or demand_request_checksum(payload)
    existing = find_cycle_for_key(session, payload.loja_id, key, checksum)
    if existing:
        return enrich_cycle(session, existing)
    provenance = provenance or {}
    cut = date.fromisoformat(provenance["data_corte"]) if provenance.get("data_corte") else datetime.now(BAHIA).date()
    warnings = [
        "Pedidos em trânsito do ERP não entram no cálculo. Confira no sistema operacional da loja.",
    ]
    warnings.extend(source_warnings or [])
    if payload.demonstracao:
        warnings.append("Análise com dados sintéticos de demonstração.")
    lines: list[dict[str, Any]] = []
    skipped = 0
    for item in source_items if source_items is not None else (payload.linhas or (DEMO_PRODUCTS if payload.demonstracao else [])):
        if payload.categoria and (item.categoria or "").casefold() != payload.categoria.casefold():
            skipped += 1
            continue
        if payload.marca and (item.marca or "").casefold() != payload.marca.casefold():
            skipped += 1
            continue
        sim = simulate_product(item, payload, cut)
        result = sim["resultado"]
        insufficient = item.dados_pendentes or result["estado"] != "calculada" or result["necessidade"] is None
        suggested = 0 if insufficient else int(result["necessidade"])
        available = int(result["disponivel"] if result.get("disponivel") is not None else item.saldo)
        code, reason = classify_line({
            "saldo": available,
            "quantidade_sugerida": suggested,
            "alvo": result.get("alvo") or item.alvo,
            "resultado_cobertura": result,
            "vendas_periodo": item.vendas,
            "unidade": item.unidade,
        }, payload.cobertura_dias)
        if insufficient:
            code, reason = "dados_insuficientes", item.dados_pendentes or (result["pendencias"] or [reason])[0]
            suggested = 0
        if provenance and not item.adaptativa:
            result["inicio"] = provenance["inicio"]
            result["fim_exclusivo"] = provenance["fim_exclusivo"]
        dump = item.model_dump(mode="json", exclude_none=True)
        for extra in ("vendas", "devolucoes", "dias_observados", "simulacao"):
            dump.pop(extra, None)
        lines.append({
            **dump,
            "saldo": available,
            "alvo": int(result["alvo"] or 0),
            "entrada_elegivel": int(result.get("entrada_elegivel") or 0),
            "quantidade_sugerida": suggested,
            "quantidade": suggested,
            "origem": "cobertura" if item.origem in {"manual", "demonstracao"} else item.origem,
            "resultado_cobertura": {k: v for k, v in result.items() if k not in {"projecao", "janelas"}},
            "vendas_periodo": item.vendas,
            "consumo_medio": result.get("taxa"),
            "dias_cobertura": result.get("cobertura_atual"),
            "situacao": code,
            "motivo_sugestao": reason,
            "prioridade": _priority(code, payload.priorizar_rupturas),
            "excluida": False,
            "simulacao": None if insufficient else {"leitura": sim["leitura"], "politica": sim["politica"]},
        })
    if skipped:
        warnings.append(f"{skipped} produto(s) ficaram de fora pelos filtros de marca ou categoria.")
    usable = [row for row in lines if row.get("simulacao")]
    coverage_mode = bool(usable) and len(usable) == len(lines)
    cycle_lines = [_line_payload(row, coverage_mode=coverage_mode) for row in lines]
    reading = CycleInput(
        loja_id=payload.loja_id, autor=payload.autor, modo="cobertura" if coverage_mode else "manual",
        orcamento=payload.orcamento, permitir_compra_parcial=payload.permitir_compra_parcial,
        linhas=cycle_lines,
    )
    if refresh_cycle:
        cycle = refresh_cycle
        previous = current(session, cycle)
        stored = {**previous, "linhas": [line_state(line) for line in cycle_lines], "avisos": []}
    else:
        cycle = create_cycle(session, reading, key, request_checksum=checksum)
        revision = session.get(CycleRevision, (cycle.id, cycle.versao))
        stored = {**revision.estado, "linhas": [dict(row) for row in revision.estado["linhas"]]}
    extras = {row["sku"]: row for row in lines}
    for item in stored["linhas"]:
        extra = extras[item["sku"]]
        item.update(
            situacao=extra["situacao"], motivo_sugestao=extra["motivo_sugestao"],
            vendas_periodo=extra.get("vendas_periodo"), consumo_medio=extra.get("consumo_medio"),
            dias_cobertura=extra.get("dias_cobertura"), categoria=extra.get("categoria"),
            excluida=False,
        )
        item["quantidade_sugerida"] = extra["quantidade_sugerida"]
        item["resultado_cobertura"] = extra["resultado_cobertura"]
        item["leitura_demanda"] = extra["simulacao"]
        if payload.modo in MANAGED_ERP_MODES and extra["situacao"] == "dados_insuficientes":
            item["bloqueio_plano"] = True
        if extra.get("unidade_demanda_nao_validada"):
            item["unidade_demanda_nao_validada"] = True
            if extra["situacao"] != "dados_insuficientes":
                warning = "Estimativa sem equivalência de unidades validada para cotação."
                item["motivo_sugestao"] = f"{item['motivo_sugestao']} {warning}"
    stored["avisos"] = list(dict.fromkeys([*(stored.get("avisos") or []), *warnings]))
    stored["proveniencia"] = provenance
    analysis_mode = "cobertura"
    if payload.modo in MANAGED_ERP_MODES:
        source = provenance.get("origem", "")
        analysis_mode = "erp_sincronizado" if source.startswith("estoque-operator:") else "erp_direto"
    stored["modo_analise"] = analysis_mode
    stored["filtros"] = {
        "janela_dias": payload.janela_dias, "cobertura_dias": payload.cobertura_dias,
        "prazo_dias": payload.prazo_dias, "seguranca_dias": payload.seguranca_dias,
        "mes": payload.mes, "categoria": payload.categoria, "marca": payload.marca,
        "priorizar_rupturas": payload.priorizar_rupturas, "demonstracao": payload.demonstracao,
    }
    if refresh_cycle:
        preserve_adjustments(session, cycle, previous, stored)
        cycle.leitura = reading.model_dump(mode="json")
        save(session, cycle, stored, payload.autor, "atualizar_demanda")
    else:
        revision.estado = stored
    session.flush()
    view = enrich_cycle(session, cycle)
    view["avisos"] = stored["avisos"]
    return view


def preserve_adjustments(session, cycle, previous, updated):
    baseline = session.scalar(select(CycleRevision).where(
        CycleRevision.ciclo_id == cycle.id, CycleRevision.etapa.in_(["leitura", "atualizar_demanda"]),
    ).order_by(CycleRevision.versao.desc()).limit(1))
    original = {line["sku"]: line for line in baseline.estado["linhas"]}
    by_sku = {line["sku"]: line for line in previous["linhas"]}
    discarded = 0
    for line in updated["linhas"]:
        old = by_sku.get(line["sku"])
        if old is None:
            continue
        before = original.get(line["sku"], {})
        fields = set(old.get("campos_ajustados", []))
        fields.update(field for field in ("quantidade", "excluida", "prioridade") if old.get(field) != before.get(field))
        if not fields:
            continue
        if old["unidade"] != line["unidade"] or (
            old["quantidade"] and (line.get("bloqueio_plano") or line.get("unidade_demanda_nao_validada"))
        ):
            discarded += 1
            continue
        line.update({field: old[field] for field in fields})
        line["campos_ajustados"] = sorted(fields)
        for field in ("quantidade_antes_exclusao", "motivo"):
            if field in old:
                line[field] = old[field]
    present = {line["sku"] for line in updated["linhas"]}
    discarded += sum(
        bool(line.get("campos_ajustados") or any(
            line.get(field) != original.get(sku, {}).get(field)
            for field in ("quantidade", "excluida", "prioridade")
        )) for sku, line in by_sku.items() if sku not in present
    )
    if discarded:
        updated["avisos"].append(f"Confira {discarded} ajuste(s) na revisão anterior após a mudança dos dados no ERP.")


def generate_purchase_list(session, cycle) -> dict[str, Any]:
    return enrich_cycle(session, cycle)


def import_purchase_list(
    session: Session, loja_id: str, autor: str, filename: str, content: bytes, key: str,
) -> dict[str, Any]:
    checksum = digest(["importar", loja_id, autor, filename, sha256(content).hexdigest()])
    existing = find_cycle_for_key(session, loja_id, key, checksum)
    if existing:
        return enrich_cycle(session, existing)
    rows = list(read_table(
        filename, content, {"sku", "descricao", "quantidade", "unidade"},
        aliases={"codigo_interno": "sku", "descrição": "descricao", "qtd": "quantidade",
                 "quantidade_solicitada": "quantidade"},
    ))
    if not rows:
        raise ValueError("A lista precisa conter ao menos um produto.")
    lines = []
    for row in rows:
        qty = table_quantity(row, "quantidade")
        cost = row.fields.get("custo_referencia")
        parsed = parse_price(str(cost)) if cost is not None and cost != "" else None
        if cost is not None and cost != "" and parsed is None:
            raise ValueError(f"{row.source}: confira o custo de referência em reais.")
        lines.append(Line(
            sku=required_text(row, "sku", 120),
            descricao=required_text(row, "descricao", 1000),
            unidade=required_text(row, "unidade", 40),
            saldo=0, alvo=qty, quantidade=qty,
            origem=row.source[:300],
            marca=(str(row.fields["marca"]).strip() if row.fields.get("marca") else None),
            referencia=(str(row.fields["referencia"]).strip() if row.fields.get("referencia") else None),
            ean=(str(row.fields["ean"]).strip() if row.fields.get("ean") else None),
            custo_referencia=parsed,
        ))
    cycle = create_cycle(session, CycleInput(loja_id=loja_id, autor=autor, modo="arquivo", linhas=lines), key,
                         request_checksum=checksum)
    revision = session.get(CycleRevision, (cycle.id, cycle.versao))
    revision.estado = {**revision.estado, "linhas": [
        {**item, "situacao": "reposicao_necessaria" if item["quantidade"] else "estoque_saudavel",
         "motivo_sugestao": f"Importado de {source.source}.", "excluida": False,
         "evidencia_importacao": {"arquivo": filename, "linha": source.line, "aba": source.worksheet}}
        for item, source in zip(revision.estado["linhas"], rows, strict=True)
    ]}
    session.flush()
    return enrich_cycle(session, cycle)


DEMO_PRODUCTS = (
    DemandItem(
        sku="A", descricao="Filtro de óleo CG 160", unidade="UN", saldo=5, alvo=0, vendas=30,
        marca="Honda", categoria="filtros", custo_referencia=Decimal("12.00"), origem="demonstracao",
    ),
    DemandItem(
        sku="B", descricao="Cabo de embreagem Titan 160", unidade="UN", saldo=20, alvo=0, vendas=10,
        marca="Honda", categoria="cabos", custo_referencia=Decimal("18.00"), origem="demonstracao",
    ),
    DemandItem(
        sku="C", descricao="Pastilha de freio dianteira CG 160 CBS", unidade="UN", saldo=0, alvo=0, vendas=15,
        marca="Cobreq", categoria="freios", custo_referencia=Decimal("8.00"), origem="demonstracao",
    ),
)
