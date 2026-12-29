"""Ferramentas do Agente de Estoque (Phase 4). Reutiliza catalog/, planning/ e workflows/."""
from dataclasses import replace
from datetime import UTC, datetime, time, timedelta
from decimal import Decimal
from typing import Any, Literal
from zoneinfo import ZoneInfo

from pydantic import Field
from sqlalchemy import select

from app import replenishment as operation
from app.application.demand import AnalyzeDemandInput, analyze_demand, create_restock_demand, load_restock_demand, read_erp
from app.application.exports import rows_to_csv
from app.catalog.monthly_erp import MonthWindow, current_catalog, cci_sales, month_window, tagplus_client, tagplus_sales, tagplus_token
from app.catalog.stock_erp import (
    MAX_QUANTITY, ERPUnavailable, FIELDS, STORES, catalog_cost, catalog_sku, catalog_unit, quantity, resolve_store,
    source_client,
)
from app.ingestion.stock_tables import read_table
from app.models.entities import PurchaseCycle, Replenishment
from app.planning.cycle import cents, reais
from app.planning.demand import Policy as DemandPolicy, coverage
from app.policies.schema import StoreId
from app.policies.service import get_active_policy
from app.pricing.monthly_agent import MonthlyRun, aggregate_sales
from app.storage.repositories import Conflict
from app.workflows import purchase_cycle as flow
from app.agents.context import AgentContext
from app.agents.guardrails import GuardrailViolation, ensure_tool_allowed, sanitize_untrusted_text, validate_store_scope, wrap_untrusted_payload
from app.agents.runtime import AgentTool
from app.agents.schemas import StrictModel


class StoreOnlyArgs(StrictModel):
    loja_id: StoreId | None = None


class DirectDemandArgs(StoreOnlyArgs):
    dias: Literal[30, 60, 90] | None = None
    cobertura_dias: int | None = Field(default=None, ge=1, le=365)
    seguranca_dias: int | None = Field(default=None, ge=0, le=180)
    orcamento_reais: str | None = None
    permitir_compra_parcial: bool | None = None


class WindowArgs(StrictModel):
    loja_id: StoreId | None = None
    mes: str | None = Field(default=None, pattern=r"^\d{4}-\d{2}$")
    dias: Literal[30, 60, 90] | None = None


class CoverageArgs(StrictModel):
    loja_id: StoreId | None = None
    leitura: dict[str, Any]
    politica: dict[str, Any] | None = None


class StockSnapshotArgs(StrictModel):
    loja_id: StoreId | None = None
    ciclo_id: str | None = None
    itens: list[dict[str, Any]] | None = None


class PreliminaryListArgs(StrictModel):
    loja_id: StoreId | None = None
    modo: Literal["manual", "arquivo", "erp", "mensal", "cobertura"] = "manual"
    orcamento_reais: str | None = None
    permitir_compra_parcial: bool | None = None
    linhas: list[dict[str, Any]] = Field(max_length=5000)
    reutilizar_ciclo_aberto: bool = True


def _resolve_store(ctx: AgentContext, loja_id: str | None):
    target = validate_store_scope(ctx.loja_id, loja_id)
    return target, STORES[target]


def listar_lojas(ctx: AgentContext, args: StoreOnlyArgs) -> dict[str, Any]:
    target, store = _resolve_store(ctx, args.loja_id)
    erp_available = False
    warning = None
    try:
        with source_client(ctx.settings.erp_source_env_file) as client:
            erp_available = resolve_store(client, store) is not None
    except ERPUnavailable as err:
        warning = str(err)
    return {
        "loja_autorizada": {"id": store.alias, "nome": store.name, "provider": store.provider, "erp_disponivel": erp_available},
        "aviso": warning,
    }


def consultar_politicas(ctx: AgentContext, args: StoreOnlyArgs) -> dict[str, Any]:
    target, _ = _resolve_store(ctx, args.loja_id)
    with ctx.db.transaction() as session:
        policy = get_active_policy(session, target)
    ctx.add_evidence("politica_loja", f"Política vigente v{policy['versao']} ({policy['estado']}) da loja {target}.")
    return policy


def consultar_estoque(ctx: AgentContext, args: StockSnapshotArgs) -> dict[str, Any]:
    target, store = _resolve_store(ctx, args.loja_id)
    cycle_id = args.ciclo_id or ctx.ciclo_id
    if cycle_id:
        with ctx.db.transaction() as session:
            cycle = ctx.require_cycle(session, cycle_id)
            view = flow.view(session, cycle)
        ctx.add_evidence("ciclo_local", f"Estoque carregado do ciclo {cycle.id} (v{cycle.versao}).")
        return {"origem": "ciclo_local", "ciclo_id": cycle.id, "itens": view["linhas"], "erp_disponivel": False}

    try:
        with source_client(ctx.settings.erp_source_env_file) as client:
            store_id = resolve_store(client, store)
            if not store_id:
                raise ERPUnavailable("Loja sem vínculo único no catálogo sincronizado.")
            catalog = current_catalog(client, store, store_id)
        items = []
        for ext_id, row in sorted(catalog.items()):
            try:
                sku = catalog_sku(row, store.provider)
                reference_cost = catalog_cost(row.get("cost_price"))
            except ValueError as err:
                ctx.add_pendency("cadastro_estoque_invalido", str(err), produto=ext_id)
                continue
            items.append({
                "erp_external_id": ext_id,
                "sku": sku,
                "descricao": sanitize_untrusted_text(row.get("description"))["texto"],
                "unidade": catalog_unit(row, store.provider),
                "saldo": quantity(row.get("stock")),
                "custo_referencia": reference_cost,
                "sincronizado_em": row.get("synced_at"),
            })
        ctx.add_evidence("erp_estoque", f"{len(items)} itens sincronizados de {store.name} ({store.provider}).")
        return {"origem": f"erp:{store.provider}", "erp_disponivel": True, "itens": items[:500], "total_itens": len(items)}
    except ERPUnavailable as err:
        ctx.add_pendency("erp_indisponivel", f"Estoque ERP indisponível: {err}", loja=target)
        fixtures = args.itens if ctx.provider_mode in {"deterministico", "simulado"} else None
        return {"origem": "indisponivel", "erp_disponivel": False, "aviso": str(err), "itens": fixtures or []}


def _sales_window(ctx: AgentContext, args: WindowArgs, now_dt: datetime) -> MonthWindow:
    if args.mes:
        if args.dias is not None:
            raise ValueError("Informe mês ou dias de janela para consulta de vendas.")
        return month_window(args.mes, now_dt)
    params = ctx.checkpoint.get("parametros", {})
    days = args.dias or params.get("janela_vendas_dias") or ctx.policy.janela_vendas_dias
    bahia = ZoneInfo("America/Bahia")
    end = datetime.combine(now_dt.astimezone(bahia).date(), time.min, tzinfo=bahia)
    return MonthWindow(f"ultimos-{days}-dias", end - timedelta(days=days), end, False)


def _sales_movements(ctx: AgentContext, store, window: MonthWindow, now_dt: datetime):
    with source_client(ctx.settings.erp_source_env_file) as client:
        store_id = resolve_store(client, store)
        if not store_id:
            raise ERPUnavailable("Loja sem vínculo único no ERP.")
        if store.provider == "cci":
            return list(cci_sales(client, store_id, window))
        token = tagplus_token(client, store_id, now_dt)
        with tagplus_client() as tg:
            return tagplus_sales(tg, token, window)


def _sales_provenance(window: MonthWindow, args: WindowArgs) -> dict[str, Any]:
    return {
        "mes": args.mes,
        "inicio": window.start.isoformat(),
        "fim_exclusivo": window.end.isoformat(),
        "parcial": window.partial,
    }


def consultar_vendas(ctx: AgentContext, args: WindowArgs) -> dict[str, Any]:
    target, store = _resolve_store(ctx, args.loja_id)
    now_dt = datetime.now(UTC)
    window = _sales_window(ctx, args, now_dt)
    provenance = _sales_provenance(window, args)
    try:
        movements = _sales_movements(ctx, store, window, now_dt)
        active = [movement for movement in movements if not movement.inactive]
        run = MonthlyRun(store, window)
        totals, blocked, _, _ = aggregate_sales(run, movements)
        for issue in run.pending:
            ctx.add_pendency("vendas_inconsistentes", issue["motivo"], produto=issue["sku"])
        net = {}
        for external_id, (by_unit, _, _) in totals.items():
            if external_id in blocked:
                continue
            if len(by_unit) != 1:
                ctx.add_pendency("unidade_venda_divergente", "Vendas com unidades divergentes.", produto=external_id)
                continue
            unit, sold = next(iter(by_unit.items()))
            net[external_id] = {"unidade": unit, "quantidade": sold}
        ctx.add_evidence("erp_vendas", f"{len(active)} movimentos de venda lidos em {window.month} ({store.provider}).", provenance)
        return {
            "erp_disponivel": True,
            **provenance,
            "movimentos_ativos": len(active),
            "vendas_liquidas_por_produto": net,
            "amostra": [
                {"external_id": m.external_id, "qtd": str(m.quantity), "devolvido": str(m.partial_return or 0), "unidade": m.unit}
                for m in active[:200]
            ],
        }
    except ERPUnavailable as err:
        ctx.add_pendency("vendas_indisponiveis", f"Vendas ERP indisponíveis para {window.month}: {err}", loja=target)
        return {"erp_disponivel": False, **provenance, "aviso": str(err), "movimentos_ativos": 0}


def consultar_devolucoes(ctx: AgentContext, args: WindowArgs) -> dict[str, Any]:
    target, store = _resolve_store(ctx, args.loja_id)
    now_dt = datetime.now(UTC)
    window = _sales_window(ctx, args, now_dt)
    provenance = _sales_provenance(window, args)
    try:
        returned = [
            {"external_id": m.external_id, "quantidade_devolvida": str(m.partial_return), "unidade": m.unit}
            for m in _sales_movements(ctx, store, window, now_dt)
            if m.partial_return and Decimal(str(m.partial_return)) > 0
        ]
        ctx.add_evidence("erp_devolucoes", f"{len(returned)} devoluções vinculadas identificadas em {window.month}.", provenance)
        return {"erp_disponivel": True, **provenance, "devolucoes": returned[:200], "total": len(returned)}
    except ERPUnavailable as err:
        ctx.add_pendency("devolucoes_indisponiveis", f"Devoluções ERP indisponíveis para {window.month}: {err}", loja=target)
        return {"erp_disponivel": False, **provenance, "aviso": str(err), "devolucoes": []}


def read_recommendation_csv(rows):
    contents = rows_to_csv([FIELDS, *rows])
    try:
        return [(row.fields["sku"], row.fields["unidade"], row.fields["erp_external_id"],
                 quantity(row.fields["estoque_alvo"])) for row in read_table(
            "recomendacoes.csv", contents.encode("utf-8"), set(FIELDS),
        )]
    except ValueError:
        return []


def recommendation_csv(rows):
    candidates = [row for row in rows if row[4] <= MAX_QUANTITY]
    expected = [(row[0], row[1], row[6], row[4]) for row in candidates]
    actual = read_recommendation_csv(candidates) if candidates else []
    if len(actual) == len(candidates):
        valid = [row for row, sent, read in zip(candidates, expected, actual, strict=True) if sent == read]
    else:
        valid = [row for row, sent in zip(candidates, expected, strict=True) if read_recommendation_csv([row]) == [sent]]
    return (rows_to_csv([FIELDS, *valid]) if valid else ""), len(rows) - len(valid)


def analisar_erp_direto(ctx: AgentContext, args: DirectDemandArgs) -> dict[str, Any]:
    target, _ = _resolve_store(ctx, args.loja_id)
    ensure_tool_allowed("criar_lista_preliminar", ctx.policy)
    if ctx.ciclo_id:
        raise GuardrailViolation("Abra uma nova execução para calcular a demanda direta.", code="ciclo_ja_vinculado")
    params = ctx.checkpoint.get("parametros") or {}
    if ctx.policy.marcas_permitidas or params.get("marcas") or params.get("categorias"):
        raise GuardrailViolation("O catálogo direto atual não oferece os filtros de marca ou categoria solicitados.",
                                 code="filtro_catalogo_incompleto")
    caps = [value for value in (ctx.policy.orcamento_centavos, cents(args.orcamento_reais),
                                cents(params.get("orcamento_reais"))) if value is not None]
    payload = AnalyzeDemandInput(
        loja_id=target, autor=ctx.autor, modo="erp_direto",
        janela_dias=args.dias or ctx.policy.janela_vendas_dias,
        cobertura_dias=args.cobertura_dias or ctx.policy.cobertura_desejada_dias,
        prazo_dias=ctx.policy.prazo_padrao_dias,
        seguranca_dias=ctx.policy.estoque_seguranca_dias if args.seguranca_dias is None else args.seguranca_dias,
        orcamento=reais(min(caps)) if caps else None,
        permitir_compra_parcial=(ctx.policy.permitir_compra_parcial and args.permitir_compra_parcial is not False
                                 and params.get("permitir_compra_parcial") is not False),
    )
    try:
        items, provenance, warnings = read_erp(payload, ctx.settings)
    except ERPUnavailable as error:
        ctx.add_pendency("erp_direto_indisponivel", str(error), loja=target)
        return {"erp_disponivel": False, "aviso": str(error)}
    for item in items:
        if wrap_untrusted_payload(item.model_dump(mode="json"))["alerta_injecao_detectada"]:
            item.dados_pendentes = "Conteúdo externo sinalizado. Confira o cadastro na origem."
        item.descricao = sanitize_untrusted_text(item.descricao)["texto"] or item.sku
    with ctx.db.transaction(write=True) as session:
        cycle = analyze_demand(session, payload, f"agent-direct-{ctx.execution_id}", source_items=items,
                               provenance=provenance, source_warnings=warnings)
        ctx.ciclo_id = cycle["id"]
    ctx.add_evidence("erp_direto", "Estoque e vendas consultados diretamente no ERP.", provenance)
    lines = cycle["linhas"]
    suggested = [{"sku": row["sku"], "quantidade": row["quantidade"]} for row in lines if row["quantidade"] > 0]
    pending = sum(row["situacao"] == "dados_insuficientes" for row in lines)
    if pending:
        ctx.add_pendency("cadastros_erp_pendentes", f"{pending} produto(s) para conferência no histórico.", loja=target)
    return {"erp_disponivel": True, "ciclo_id": cycle["id"], "produtos_analisados": len(lines),
            "quantidades_sugeridas": suggested[:200], "total_skus_sugeridos": len(suggested), "origem": provenance}


def consultar_recomendacoes(ctx: AgentContext, args: StoreOnlyArgs) -> dict[str, Any]:
    target, store = _resolve_store(ctx, args.loja_id)
    ctx.verified_inventory_lines.clear()
    ctx.verified_restock_demand = None
    try:
        payload = AnalyzeDemandInput(loja_id=target, autor=ctx.autor, modo="plano_estoque")
        prepared = load_restock_demand(payload, ctx.settings)
        origin, warnings = prepared.provenance, prepared.warnings
        validity = {"modo_analise": "plano_estoque", "proveniencia": origin}
        flow.check_restock_validity(validity)
        items, csv_rows, verified = [], [], {}
        safe_lines, details = [], dict(prepared.details)
        pending_evidence = {}
        flagged = False
        for line in prepared.lines:
            source = details[line.sku]
            plan = source["evidencia_plano"]
            raw = line.model_dump(mode="json", exclude_none=True)
            item = {**raw, "descricao": sanitize_untrusted_text(line.descricao)["texto"]}
            if wrap_untrusted_payload({"linha": raw, "plano": plan})["alerta_injecao_detectada"]:
                item["quantidade"] = 0
                flagged = True
                reason = "O conteúdo externo desta recomendação foi sinalizado. Confira a origem da linha."
                ctx.add_pendency("instrucao_em_recomendacao", reason, sku=line.sku)
                line = line.model_copy(update={"descricao": item["descricao"], "quantidade": 0})
                plan = {**plan, "pendencias": [*plan["pendencias"], reason]}
                source = {**source, "evidencia_plano": plan, "motivo_sugestao": reason,
                          "situacao": "dados_insuficientes", "bloqueio_plano": True, "quantidade_sugerida": 0}
                details[line.sku] = source
            if item["quantidade"]:
                verified[line.sku] = item.copy()
                csv_rows.append([line.sku, line.unidade, item["descricao"], line.saldo, line.saldo + item["quantidade"],
                                 raw.get("custo_referencia"), plan["externalId"], store.provider,
                                 origin["calculado_em"], plan["sincronizado_em"]])
            else:
                reason = sanitize_untrusted_text(source["motivo_sugestao"])["texto"]
                proof = {
                    "quantidade_plano": plan["suggestedQuantity"], "unidade": None if line.unidade == "?" else line.unidade,
                    "vendas_distintas": plan["distinctSales"], "prazo_dias": plan["leadTimeDays"],
                    "estoque_seguranca": plan["safetyStock"], "ponto_reposicao": plan["reorderPoint"],
                }
                pending_evidence[line.sku] = proof
                ctx.add_pendency("conferencia_recomendacoes", reason, sku=line.sku, evidencia_plano=proof)
            items.append(item)
            safe_lines.append(line)
        flow.check_restock_validity(validity)
        csv_data, omitted = recommendation_csv(csv_rows)
        if omitted:
            warnings = [*warnings, f"{omitted} linha(s) fora do CSV por código, unidade ou quantidade sem representação fiel."]
        for warning in warnings:
            ctx.add_pendency("conferencia_recomendacoes", sanitize_untrusted_text(warning)["texto"], loja=target)
        evidence = wrap_untrusted_payload({
            "csv": csv_data, "itens": items, "avisos": warnings,
        })
        data = evidence.pop("dados")
        flow.check_restock_validity(validity)
        evidence["alerta_injecao_detectada"] |= flagged
        ctx.verified_restock_demand = replace(prepared, lines=safe_lines, details=details, warnings=warnings)
        ctx.verified_inventory_lines.update(verified)
        ctx.add_evidence("erp_recomendacoes", f"{len(csv_rows)} recomendações verificadas do Estoque Operator.",
                         {**origin, "pendencias_plano": pending_evidence})
        return {"erp_disponivel": True, "origem": origin, **data, **evidence}
    except (ERPUnavailable, Conflict) as err:
        ctx.add_pendency("recomendacoes_indisponiveis", f"Recomendações ERP indisponíveis: {err}", loja=target)
        return {"erp_disponivel": False, "aviso": str(err), "csv": "", "itens": []}


def consultar_pedidos_abertos(ctx: AgentContext, args: StoreOnlyArgs) -> dict[str, Any]:
    target, _ = _resolve_store(ctx, args.loja_id)
    with ctx.db.transaction() as session:
        rows = session.execute(
            select(PurchaseCycle, Replenishment)
            .outerjoin(Replenishment, Replenishment.id == PurchaseCycle.reposicao_id)
            .where(PurchaseCycle.loja_id == target)
            .order_by(PurchaseCycle.criado_em.desc())
        ).all()
        groups = {"preparacao": [], "aprovados": [], "confirmados": [], "recebidos": []}
        for cycle, req in rows:
            state = flow.current(session, cycle)
            status = req.status if req else "em_revisao"
            group = {
                operation.APROVADA: "aprovados",
                operation.CONFIRMADA: "confirmados",
                operation.ENTREGUE: "recebidos",
            }.get(status, "preparacao")
            groups[group].append({
                "ciclo_id": cycle.id,
                "versao": cycle.versao,
                "status": status,
                "reposicao_id": cycle.reposicao_id,
                "rodada_id": cycle.rodada_id,
                "itens_positivos": sum(1 for row in state["linhas"] if row.get("quantidade", 0) > 0),
                "skus": [row["sku"] for row in state["linhas"] if row.get("quantidade", 0) > 0][:50],
            })
    warning = "O contrato de leitura disponível não informa pedidos em trânsito no ERP. Confira no ERP antes de concluir."
    ctx.add_pendency("transito_erp_nao_verificado", warning, loja=target)
    return {
        "loja_id": target,
        "ciclos_abertos": groups["preparacao"] + groups["aprovados"] + groups["confirmados"],
        "ciclos_locais_por_estado": groups,
        "pedidos_em_transito_erp": None,
        "aviso_transito_erp": warning,
    }


def calcular_cobertura(ctx: AgentContext, args: CoverageArgs) -> dict[str, Any]:
    _resolve_store(ctx, args.loja_id)
    params = ctx.checkpoint.get("parametros", {})
    pol = {
        "janela_base_dias": ctx.policy.janela_vendas_dias,
        "prazo_dias": ctx.policy.prazo_padrao_dias,
        "cobertura_dias": ctx.policy.cobertura_desejada_dias,
        "seguranca_dias": ctx.policy.estoque_seguranca_dias,
        **(args.politica or {}),
    }
    for param, field in (
        ("janela_vendas_dias", "janela_base_dias"),
        ("horizonte_dias", "cobertura_dias"),
        ("estoque_seguranca_dias", "seguranca_dias"),
    ):
        if params.get(param) is not None:
            pol[field] = params[param]
    result = coverage(args.leitura, DemandPolicy.model_validate(pol))
    ctx.add_evidence("calculo_cobertura", f"SKU {result['sku']}: necessidade {result['necessidade']}, estado {result['estado']}.")
    return result


def _items_from_context(ctx: AgentContext, args: StockSnapshotArgs) -> list[dict[str, Any]]:
    target = validate_store_scope(ctx.loja_id, args.loja_id)
    if args.itens is not None and args.ciclo_id is None:
        return args.itens
    cycle_id = args.ciclo_id or ctx.ciclo_id
    if cycle_id:
        with ctx.db.transaction() as session:
            cycle = ctx.require_cycle(session, cycle_id)
            return flow.current(session, cycle)["linhas"]
    return []


def identificar_rupturas(ctx: AgentContext, args: StockSnapshotArgs) -> dict[str, Any]:
    items = _items_from_context(ctx, args)
    ruptures, risks, investigate = [], [], []
    for item in items:
        if item.get("saldo") is None:
            continue
        saldo = int(item.get("saldo", 0) or 0)
        alvo = int(item.get("alvo", 0) or 0)
        vendas = item.get("vendas_janela")
        if saldo <= 0:
            ruptures.append({"sku": item.get("sku"), "descricao": item.get("descricao"), "saldo": saldo, "alvo": alvo})
            if vendas is not None and int(vendas) <= 1:
                investigate.append({
                    "sku": item.get("sku"),
                    "motivo": "Saldo zerado com poucas vendas aparentes; investigar histórico de disponibilidade para não presumir baixa demanda.",
                })
        elif alvo > 0 and saldo < max(1, alvo // 3):
            risks.append({"sku": item.get("sku"), "descricao": item.get("descricao"), "saldo": saldo, "alvo": alvo})
    for row in investigate:
        ctx.add_pendency("investigar_ruptura_falsa", row["motivo"], sku=row["sku"])
    return {"rupturas": ruptures, "em_risco": risks, "investigar_disponibilidade": investigate}


def identificar_excesso(ctx: AgentContext, args: StockSnapshotArgs) -> dict[str, Any]:
    items = _items_from_context(ctx, args)
    excess = []
    for item in items:
        if item.get("saldo") is None or item.get("alvo") is None:
            continue
        saldo = int(item.get("saldo", 0) or 0)
        alvo = int(item.get("alvo", 0) or 0)
        entrada = int(item.get("entrada_elegivel", 0) or 0)
        if saldo + entrada > alvo and alvo >= 0:
            excess.append({
                "sku": item.get("sku"),
                "descricao": item.get("descricao"),
                "saldo": saldo,
                "alvo": alvo,
                "excesso": saldo + entrada - alvo,
            })
    return {"itens_com_excesso": excess, "total": len(excess)}


def calcular_necessidades(ctx: AgentContext, args: StockSnapshotArgs) -> dict[str, Any]:
    items = _items_from_context(ctx, args)
    needs = []
    estimated_cents = 0
    has_missing_cost = False
    for item in items:
        if item.get("saldo") is None:
            ctx.add_pendency("saldo_indisponivel", "Saldo indisponível para cálculo de necessidade.", sku=item.get("sku"))
            continue
        saldo = int(item.get("saldo", 0) or 0)
        alvo = int(item.get("alvo", 0) or 0)
        entrada = int(item.get("entrada_elegivel", 0) or 0)
        qty = item.get("quantidade")
        if qty is None and item.get("simulacao"):
            simulation = item["simulacao"]
            cov = calcular_cobertura(ctx, CoverageArgs(leitura=simulation["leitura"], politica=simulation["politica"]))
            for pending in cov["pendencias"]:
                ctx.add_pendency("conferencia_cobertura", pending, sku=item.get("sku"))
            qty = cov["necessidade"]
            if qty is None:
                continue
        if qty is None:
            if item.get("alvo") is None:
                ctx.add_pendency("demanda_indisponivel", "Alvo ou cálculo de cobertura ausente.", sku=item.get("sku"))
                continue
            qty = max(0, alvo - saldo - entrada)
        prio = 1 if saldo <= 0 else (2 if saldo < max(1, alvo // 3) else int(item.get("prioridade", 3)))
        ref = item.get("custo_referencia")
        if qty > 0 and ref is not None:
            estimated_cents += int((Decimal(str(ref)) * 100).to_integral_value()) * int(qty)
        elif qty > 0:
            has_missing_cost = True
        needs.append({
            **item,
            "quantidade_sugerida": int(qty),
            "quantidade": int(qty),
            "prioridade": prio,
        })
    needs.sort(key=lambda r: (r["prioridade"], str(r.get("sku", ""))))
    return {
        "necessidades": needs,
        "itens_positivos": sum(1 for n in needs if n["quantidade"] > 0),
        "valor_estimado_centavos": estimated_cents,
        "itens_sem_custo_referencia": has_missing_cost,
    }


def criar_lista_preliminar(ctx: AgentContext, args: PreliminaryListArgs) -> dict[str, Any]:
    target, _ = _resolve_store(ctx, args.loja_id)
    with ctx.db.transaction(write=True) as session:
        if args.reutilizar_ciclo_aberto and ctx.ciclo_id:
            cycle = ctx.require_cycle(session, ctx.ciclo_id)
            view = flow.view(session, cycle)
            flow.check_restock_validity(view)
            ctx.add_evidence("ciclo_reutilizado", f"Ciclo existente {cycle.id} (v{cycle.versao}) reutilizado.")
            return {"reutilizado": True, "ciclo": view}
        if ctx.ciclo_id:
            raise ValueError("A execução já está vinculada a um ciclo de compra.")
        lines = args.linhas
        mode = args.modo
        prepared = ctx.verified_restock_demand
        review_only = prepared is not None and prepared.has_recommendations and not ctx.verified_inventory_lines
        if review_only:
            pending_skus = {line.sku for line in prepared.lines}
            if any(not isinstance(line.get("sku"), str) or line["sku"] not in pending_skus for line in lines):
                raise GuardrailViolation("Use os SKUs do plano de estoque verificado para preparar a revisão.")
            lines, mode = [], "erp"
        elif prepared is not None or ctx.provider_mode in {"openai", "compatible"}:
            skus = [line.get("sku") for line in lines]
            if any(not isinstance(sku, str) or sku not in ctx.verified_inventory_lines for sku in skus):
                raise GuardrailViolation("Use recomendações ERP recentes e verificadas para persistir a lista.")
            lines = []
            for sku in skus:
                line = ctx.verified_inventory_lines[sku]
                priority = 1 if line["saldo"] == 0 else 2 if line["saldo"] < max(1, line["alvo"] // 3) else 3
                lines.append({**line, "prioridade": priority})
            mode = "erp"
        params = ctx.checkpoint.get("parametros", {})
        budgets = [value for value in (
            cents(args.orcamento_reais),
            cents(params.get("orcamento_reais")),
            ctx.policy.orcamento_centavos,
        ) if value is not None]
        budget = reais(min(budgets)) if budgets else None
        partial = (
            ctx.policy.permitir_compra_parcial
            and params.get("permitir_compra_parcial", True)
            and args.permitir_compra_parcial is not False
        )
        payload = flow.CycleInput.model_validate({
            "loja_id": target,
            "autor": ctx.autor,
            "modo": mode,
            "orcamento": budget,
            "permitir_compra_parcial": partial,
            "linhas": lines,
        })
        if not review_only and not any(flow.line_state(row)["quantidade"] > 0 for row in payload.linhas):
            raise ValueError("A lista preliminar precisa conter uma necessidade positiva.")
        checksum = flow.digest(payload.model_dump(mode="json"))
        if prepared is not None:
            selected = {line.sku: line for line in payload.linhas}
            supplied = [selected.get(line.sku, line) for line in prepared.lines
                        if line.sku in selected or prepared.details[line.sku]["bloqueio_plano"]]
            prepared = replace(prepared, lines=supplied)
            checksum = flow.digest(["plano_estoque", checksum, prepared.checksum()])
        if args.reutilizar_ciclo_aberto:
            existing = session.scalar(
                select(PurchaseCycle)
                .where(PurchaseCycle.loja_id == target, PurchaseCycle.reposicao_id.is_(None),
                       PurchaseCycle.resumo == checksum)
                .order_by(PurchaseCycle.criado_em.desc())
                .limit(1)
            )
            if existing:
                view = flow.view(session, existing)
                flow.check_restock_validity(view)
                if prepared is not None and existing.versao != 1:
                    raise Conflict("Este ciclo já foi ajustado. Abra a lista no Histórico e confira a revisão vigente.")
                ctx.ciclo_id = existing.id
                ctx.add_evidence("ciclo_reutilizado", f"Ciclo existente {existing.id} reutilizado sem duplicar a compra.")
                return {"reutilizado": True, "ciclo": view}
        if prepared is not None:
            state = create_restock_demand(session, payload, f"agent-{ctx.execution_id}",
                                          prepared, request_checksum=checksum)
            ctx.ciclo_id = state["id"]
            ctx.add_evidence("ciclo_preliminar", f"Ciclo {ctx.ciclo_id} criado para revisão humana.")
            return {"reutilizado": False, "ciclo": state}
        cycle = flow.create_cycle(session, payload, f"agent-{ctx.execution_id}")
        ctx.ciclo_id = cycle.id
        view = flow.view(session, cycle)
    ctx.add_evidence("lista_preliminar", f"Lista preliminar salva no ciclo {view['id']} com {len(view['linhas'])} itens.")
    return {"reutilizado": False, "ciclo": view}


INVENTORY_TOOLS = [
    AgentTool("analisar_erp_direto", "Consulta estoque e vendas diretamente no ERP e salva uma lista revisável.", DirectDemandArgs, analisar_erp_direto, ("estoque",)),
    AgentTool("listar_lojas", "Lista a loja autorizada e verifica disponibilidade do Estoque Operator.", StoreOnlyArgs, listar_lojas, ("coordenador", "estoque")),
    AgentTool("consultar_politicas", "Consulta a política operacional vigente da loja.", StoreOnlyArgs, consultar_politicas, ("coordenador", "estoque", "cotacao", "comprador")),
    AgentTool("consultar_estoque", "Consulta o saldo sincronizado do ERP ou do ciclo local.", StockSnapshotArgs, consultar_estoque, ("coordenador", "estoque")),
    AgentTool("consultar_vendas", "Consulta movimentos de venda da loja no ERP.", WindowArgs, consultar_vendas, ("estoque",)),
    AgentTool("consultar_devolucoes", "Consulta devoluções vinculadas no período.", WindowArgs, consultar_devolucoes, ("estoque",)),
    AgentTool("consultar_recomendacoes", "Carrega o plano vigente e sinaliza pendências de estoque.", StoreOnlyArgs, consultar_recomendacoes, ("estoque",)),
    AgentTool("consultar_pedidos_abertos", "Lista ciclos e pedidos ainda não entregues da loja.", StoreOnlyArgs, consultar_pedidos_abertos, ("coordenador", "estoque")),
    AgentTool("calcular_cobertura", "Calcula necessidade por cobertura usando o motor determinístico.", CoverageArgs, calcular_cobertura, ("estoque",)),
    AgentTool("identificar_rupturas", "Identifica rupturas, riscos e itens com estoque zero e poucas vendas.", StockSnapshotArgs, identificar_rupturas, ("estoque",)),
    AgentTool("identificar_excesso", "Identifica itens com saldo acima do alvo.", StockSnapshotArgs, identificar_excesso, ("estoque",)),
    AgentTool("calcular_necessidades", "Calcula necessidades priorizadas e valor estimado determinístico.", StockSnapshotArgs, calcular_necessidades, ("estoque",)),
    AgentTool("criar_lista_preliminar", "Cria ou reutiliza ciclo de compra preliminar com a lista calculada.", PreliminaryListArgs, criar_lista_preliminar, ("estoque",)),
]
