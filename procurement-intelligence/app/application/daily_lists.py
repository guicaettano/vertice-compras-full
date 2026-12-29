"""Renovação da demanda do ERP e persistência da lista ativa por loja."""
import logging
from datetime import UTC, timedelta
from decimal import Decimal
from pathlib import Path

from sqlalchemy import inspect, select

from app.application import demand, presentation
from app.catalog.stock_erp import ERPUnavailable, STORES
from app.models.entities import CycleRevision, DailyPurchaseList, PurchaseCycle, now
from app.policies.service import get_active_policy
from app.replenishment import iso
from app.storage.repositories import Conflict
from app.workflows import purchase_cycle as flow

INTERVAL = timedelta(hours=24)
ACTOR = "Atualização diária do ERP"
logger = logging.getLogger(__name__)


def managed_payload(payload, policy):
    if payload.demonstracao or payload.linhas:
        raise ValueError("A análise usa dados do ERP. Para exemplos ou linhas manuais, escolha outra fonte.")
    if policy["marcas_permitidas"] or payload.marca or payload.categoria:
        raise ValueError("A análise do ERP não oferece os filtros de marca ou categoria exigidos.")
    ceiling = policy["orcamento_centavos"]
    caps = [value for value in (payload.orcamento, Decimal(ceiling) / 100 if ceiling is not None else None)
            if value is not None]
    defaults = {
        "prazo_dias": "prazo_padrao_dias",
        "janela_dias": "janela_vendas_dias",
        "cobertura_dias": "cobertura_desejada_dias",
        "seguranca_dias": "estoque_seguranca_dias",
    }
    return payload.model_copy(update={
        "orcamento": min(caps) if caps else None,
        "permitir_compra_parcial": payload.permitir_compra_parcial and policy["permitir_compra_parcial"],
        **{field: policy[key] for field, key in defaults.items() if field not in payload.model_fields_set},
    })


def check_policy(session, store, policy):
    if get_active_policy(session, store)["parametros"] != policy:
        raise Conflict("A política da loja mudou durante a leitura do ERP. Repita a análise.")


def register(session, payload, cycle_id, timestamp):
    row = session.get(DailyPurchaseList, payload.loja_id)
    if row is None:
        row = DailyPurchaseList(loja_id=payload.loja_id)
        session.add(row)
    row.ciclo_id = cycle_id
    row.parametros = payload.model_dump(mode="json", exclude_unset=True)
    row.atualizado_em = timestamp


def _latest_legacy(session, store):
    return session.execute(select(PurchaseCycle, CycleRevision).join(
        CycleRevision, CycleRevision.ciclo_id == PurchaseCycle.id,
    ).where(
        PurchaseCycle.loja_id == store, CycleRevision.versao == 1,
        CycleRevision.estado["modo_analise"].as_string().in_(["erp_sincronizado", "erp_direto"]),
        CycleRevision.estado["filtros"]["mes"].as_string().is_(None),
    ).order_by(PurchaseCycle.criado_em.desc(), PurchaseCycle.id).limit(1)).first()


def active(session, store):
    row = session.get(DailyPurchaseList, store)
    if row:
        cycle, timestamp = flow.get_cycle(session, row.ciclo_id), row.atualizado_em
    else:
        legacy = _latest_legacy(session, store)
        if not legacy:
            return None
        cycle, revision = legacy
        timestamp = revision.criado_em
    return {**presentation.enrich_cycle(session, cycle), "demanda_atualizada_em": iso(timestamp)}


def analysis_result(session, cycle):
    result = presentation.enrich_cycle(session, cycle)
    row = session.get(DailyPurchaseList, cycle.loja_id)
    if row and row.ciclo_id == cycle.id:
        result["demanda_atualizada_em"] = iso(row.atualizado_em)
    return result


def _enroll_legacy(session, store):
    legacy = _latest_legacy(session, store)
    if legacy:
        cycle, revision = legacy
        fields = ("janela_dias", "cobertura_dias", "prazo_dias", "seguranca_dias", "priorizar_rupturas")
        filters = revision.estado["filtros"]
        params = demand.AnalyzeDemandInput(
            loja_id=store, modo="erp_automatico", autor=ACTOR, orcamento=cycle.leitura["orcamento"],
            permitir_compra_parcial=cycle.leitura["permitir_compra_parcial"],
            **{field: filters[field] for field in fields if field in filters},
        )
        register(session, params, cycle.id, revision.criado_em)


def refresh_store(db, settings, store):
    with db.transaction() as session:
        row = session.get(DailyPurchaseList, store)
        if row is None:
            has_history = _latest_legacy(session, store) is not None
        else:
            timestamp, cycle_id, params = row.atualizado_em, row.ciclo_id, row.parametros
            last_success = timestamp if timestamp.tzinfo else timestamp.replace(tzinfo=UTC)
            if now() - last_success < INTERVAL:
                return
            policy = get_active_policy(session, store)["parametros"]
    if row is None:
        if has_history:
            with db.transaction(write=True) as session:
                if session.get(DailyPurchaseList, store) is None:
                    _enroll_legacy(session, store)
            refresh_store(db, settings, store)
        return
    payload = demand.AnalyzeDemandInput.model_validate({**params, "autor": ACTOR})
    effective = managed_payload(payload, policy)
    items, provenance, warnings = demand.read_erp(effective, settings)
    with db.transaction(write=True) as session:
        row = session.get(DailyPurchaseList, store)
        if row is None or row.ciclo_id != cycle_id or row.atualizado_em != timestamp:
            return
        check_policy(session, store, policy)
        cycle = flow.get_cycle(session, cycle_id)
        key = flow.digest(["lista-diaria", cycle_id, timestamp.isoformat()])
        view = demand.analyze_demand(
            session, effective, key, source_items=items, provenance=provenance, source_warnings=warnings,
            refresh_cycle=cycle if cycle.reposicao_id is None else None,
        )
        row.ciclo_id = view["id"]
        row.atualizado_em = now()


def refresh_all(db, settings):
    url = db.engine.url
    if db.sqlite and url.database not in (None, ":memory:") and url.query.get("uri") != "true":
        if not Path(url.database).is_file():
            return
    if not inspect(db.engine).has_table(DailyPurchaseList.__tablename__):
        return
    for store in STORES:
        try:
            refresh_store(db, settings, store)
        except (ERPUnavailable, Conflict, ValueError) as error:
            logger.warning("Atualização da lista de %s adiada (%s).", store, type(error).__name__)
