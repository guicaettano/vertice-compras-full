"""Entrada transacional da análise compartilhada pelo painel e pelo serviço."""
from app import replenishment as operation
from app.application import daily_lists, demand, presentation
from app.policies.service import get_active_policy
from app.storage.repositories import Conflict
from app.workflows import purchase_cycle as flow


def run_analysis(payload, db, settings, idempotency_key, *, clock=None, before_write=None, on_result=None):
    def complete(session, result):
        if on_result is not None:
            on_result(session, result)
        return result

    original_payload = payload
    checksum = demand.demand_request_checksum(payload)
    managed_erp = payload.modo in demand.MANAGED_ERP_MODES
    with db.transaction(write=on_result is not None) as session:
        previous = flow.find_cycle_for_key(session, payload.loja_id, idempotency_key, checksum)
        if previous:
            result = daily_lists.analysis_result(session, previous) if managed_erp else presentation.enrich_cycle(session, previous)
            return complete(session, result)
        policy = get_active_policy(session, payload.loja_id)["parametros"] if managed_erp else None

    if payload.modo == "plano_estoque":
        prepared = demand.load_restock_demand(payload, settings)
        with db.transaction(write=True) as session:
            if before_write is not None:
                before_write(session)
            return complete(session, demand.create_restock_demand(session, payload, idempotency_key, prepared))
    items, provenance, warnings = None, None, None
    if policy is not None:
        payload = daily_lists.managed_payload(payload, policy)
    if (managed_erp or payload.modo in {"erp", "mensal"} or not payload.linhas) and not payload.demonstracao:
        items, provenance, warnings = demand.read_erp(payload, settings)
    with db.transaction(write=True) as session:
        if before_write is not None:
            before_write(session)
        if policy is not None and get_active_policy(session, payload.loja_id)["parametros"] != policy:
            raise Conflict("A política da loja mudou durante a leitura do ERP. Repita a análise.")
        previous = flow.find_cycle_for_key(session, payload.loja_id, idempotency_key, checksum)
        if previous:
            result = daily_lists.analysis_result(session, previous) if managed_erp else presentation.enrich_cycle(session, previous)
            return complete(session, result)
        result = demand.analyze_demand(session, payload, idempotency_key, source_items=items,
                                       provenance=provenance, source_warnings=warnings, request_checksum=checksum)
        if managed_erp and original_payload.mes is None:
            timestamp = (clock or daily_lists.now)()
            daily_lists.register(session, original_payload, result["id"], timestamp)
            result["demanda_atualizada_em"] = operation.iso(timestamp)
        return complete(session, result)
