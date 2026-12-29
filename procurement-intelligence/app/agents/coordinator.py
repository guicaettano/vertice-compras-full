"""Coordenador Vértice (Phase 3): interpreta objetivos, coordena subagentes, retoma e cancela execuções."""
import hashlib
import time
from typing import Any

from sqlalchemy import select

from app import replenishment as operation
from app.config import Settings
from app.models.database import Database
from app.models.entities import AgentExecution, AgentExecutionEvent, PurchaseCycle, new_id, now
from app.policies.schema import AutonomyLimits, StoreId, StorePolicySchema
from app.policies.service import get_active_policy
from app.storage.repositories import Conflict, Missing
from .context import AgentContext
from .guardrails import ExecutionCancelled, GuardrailViolation, LimitExceeded, validate_cycle_scope
from .instructions import COORDINATOR_INSTRUCTIONS
from .inventory_agent import run_inventory_agent
from .objectives import ObjectiveParameters, parse_objective
from .purchasing_agent import run_purchasing_agent
from .runtime import AgentRunner, AgentTool, ModelProvider, resolve_provider
from .schemas import AgentId, CoordinatorReport, InventoryReport, PurchasingReport, SourcingReport, StrictModel
from .sourcing_agent import run_sourcing_agent
from .tools.inventory import INVENTORY_TOOLS, StoreOnlyArgs, consultar_pedidos_abertos, consultar_politicas
from .tools.purchasing import PURCHASING_TOOLS
from .tools.sourcing import SOURCING_TOOLS


class ObjectiveClarification(ValueError):
    def __init__(self, issues: list[str]):
        self.issues = issues
        super().__init__(" ".join(issues))


def _effective_limits(policy: StorePolicySchema, requested: AutonomyLimits | None) -> AutonomyLimits:
    maximum = policy.limites_autonomia.model_dump()
    provided = requested.model_dump(exclude_unset=True) if requested else {}
    return AutonomyLimits.model_validate({
        name: min(value, provided.get(name, value)) for name, value in maximum.items()
    })


def _bind_delegated_cycle(ctx: AgentContext, cycle_id: str | None) -> None:
    if cycle_id and cycle_id != ctx.ciclo_id:
        raise GuardrailViolation("A delegação deve usar o ciclo autorizado para esta execução.")


class DelegateArgs(StrictModel):
    objetivo: str
    ciclo_id: str | None = None
    parametros: dict[str, Any] = {}


def _build_coordinator_tools(provider: ModelProvider, agents_used: list[str], reports: dict[str, Any]) -> list[AgentTool]:
    def delegate_inventory(ctx: AgentContext, args: DelegateArgs) -> dict[str, Any]:
        _bind_delegated_cycle(ctx, args.ciclo_id)
        agents_used.append("estoque")
        rep = run_inventory_agent(ctx, provider, args.objetivo, params={**ObjectiveParameters.model_validate(args.parametros).model_dump(exclude_none=True),
                    **ctx.checkpoint.get("parametros", {})})
        reports["inventario"] = rep.model_dump() | {"loja": ctx.loja_id, "ciclo_id": ctx.ciclo_id}
        return reports["inventario"]

    def delegate_sourcing(ctx: AgentContext, args: DelegateArgs) -> dict[str, Any]:
        _bind_delegated_cycle(ctx, args.ciclo_id)
        agents_used.append("cotacao")
        rep = run_sourcing_agent(ctx, provider, args.objetivo, params={**ObjectiveParameters.model_validate(args.parametros).model_dump(exclude_none=True),
                    **ctx.checkpoint.get("parametros", {})})
        reports["cotacao"] = rep.model_dump() | {"loja": ctx.loja_id, "ciclo_id": ctx.ciclo_id}
        return reports["cotacao"]

    def delegate_purchasing(ctx: AgentContext, args: DelegateArgs) -> dict[str, Any]:
        _bind_delegated_cycle(ctx, args.ciclo_id)
        agents_used.append("comprador")
        rep = run_purchasing_agent(ctx, provider, args.objetivo, params={**ObjectiveParameters.model_validate(args.parametros).model_dump(exclude_none=True),
                    **ctx.checkpoint.get("parametros", {})})
        reports["comprador"] = rep.model_dump() | {"loja": ctx.loja_id, "ciclo_id": ctx.ciclo_id}
        return reports["comprador"]

    return [
        *[t for t in INVENTORY_TOOLS if "coordenador" in t.allowed_agents],
        *[t for t in SOURCING_TOOLS if "coordenador" in t.allowed_agents],
        *[t for t in PURCHASING_TOOLS if "coordenador" in t.allowed_agents],
        AgentTool("delegar_agente_estoque", "Aciona o Agente de Estoque para calcular necessidades e rupturas.", DelegateArgs, delegate_inventory, ("coordenador",)),
        AgentTool("delegar_agente_cotacao", "Aciona o Agente de Cotação para verificar fornecedores, ofertas e lacunas.", DelegateArgs, delegate_sourcing, ("coordenador",)),
        AgentTool("delegar_agente_comprador", "Aciona o Agente Comprador para simular cenários, orçamento e rascunhos de pedido.", DelegateArgs, delegate_purchasing, ("coordenador",)),
    ]


def serialize_execution(row: AgentExecution, events: list[AgentExecutionEvent] | None = None) -> dict[str, Any]:
    data = {
        "id": row.id,
        "loja_id": row.loja_id,
        "ciclo_id": row.ciclo_id,
        "agente_id": row.agente_id,
        "objetivo": row.objetivo,
        "estado": row.estado,
        "modo_provedor": row.modo_provedor,
        "modelo": row.modelo,
        "etapa_atual": row.etapa_atual,
        "parametros": row.parametros,
        "ferramentas_executadas": row.ferramentas_executadas,
        "evidencias_consultadas": row.evidencias_consultadas,
        "resultado": row.resultado,
        "pendencias": row.pendencias,
        "motivo_interrupcao": row.motivo_interrupcao,
        "consumo": {
            "chamadas_modelo": row.chamadas_modelo,
            "chamadas_ferramentas": row.chamadas_ferramentas,
            "tokens_consumidos": row.tokens_consumidos,
            "custo_estimado_centavos": row.custo_estimado_centavos,
            "duracao_ms": row.duracao_ms,
            "tentativas_recuperacao": row.tentativas_recuperacao,
        },
        "cancelada": row.cancelada,
        "autor": row.autor,
        "criado_em": operation.iso(row.criado_em),
        "atualizado_em": operation.iso(row.atualizado_em),
        "concluido_em": operation.iso(row.concluido_em) if row.concluido_em else None,
    }
    if events is not None:
        data["eventos"] = [
            {
                "sequencia": ev.sequencia,
                "tipo": ev.tipo,
                "agente": ev.agente,
                "mensagem": ev.mensagem,
                "dados": ev.dados,
                "criado_em": operation.iso(ev.criado_em),
            }
            for ev in events
        ]
    return data


def _run_target_agent(
    ctx: AgentContext,
    provider: ModelProvider,
    agent_id: AgentId,
    objective: str,
    params: dict[str, Any],
) -> tuple[dict[str, Any], str]:
    if agent_id == "estoque":
        rep = run_inventory_agent(ctx, provider, objective, params=params)
        return rep.model_dump() | {"loja": ctx.loja_id, "ciclo_id": ctx.ciclo_id}, "concluida"
    if agent_id == "cotacao":
        rep = run_sourcing_agent(ctx, provider, objective, params=params)
        return rep.model_dump() | {"loja": ctx.loja_id, "ciclo_id": ctx.ciclo_id}, "concluida"
    if agent_id == "comprador":
        rep = run_purchasing_agent(ctx, provider, objective, params=params)
        return rep.model_dump() | {"loja": ctx.loja_id, "ciclo_id": ctx.ciclo_id}, "concluida"

    # Coordenador
    if provider.mode != "deterministico":
        agents_used = ctx.checkpoint.setdefault("agentes_delegados", [])
        sub_reports = ctx.checkpoint.setdefault("relatorios_delegados", {})
        runner = AgentRunner(provider)
        coord_tools = _build_coordinator_tools(provider, agents_used, sub_reports)
        prompt = (
            f"Objetivo do comprador: {objective}\n"
            f"Loja autorizada: {ctx.loja_id}\nCiclo atual: {ctx.ciclo_id or 'nenhum'}\n"
            f"Parâmetros extraídos: {params}\n"
            "Consulte política e contexto do ciclo antes de acionar os agentes necessários."
        )
        coord_report = runner.run(
            ctx=ctx,
            agent_id="coordenador",
            instructions=COORDINATOR_INSTRUCTIONS,
            prompt=prompt,
            tools=coord_tools,
            output_schema=CoordinatorReport,
        )
        payload = coord_report.model_dump() | {
            "loja_id": ctx.loja_id,
            "ciclo_id": ctx.ciclo_id,
            "parametros_utilizados": params,
            "agentes_acionados": list(dict.fromkeys(agents_used)),
            "ferramentas_executadas": [tool["ferramenta"] for tool in ctx.executed_tools],
            "inventario": sub_reports.get("inventario"),
            "cotacao": sub_reports.get("cotacao"),
            "compras": sub_reports.get("comprador"),
        }
        state = "aguardando_decisao" if coord_report.precisa_decisao_humana or ctx.pendencies else "concluida"
        return payload, state

    # Modo determinístico dinâmico do Coordenador
    agents_used = list(ctx.checkpoint.get("completed_agents", []))
    ctx.persist_checkpoint(etapa="coordenador:contexto", event_type="etapa", event_agent="coordenador", event_message="Carregando política e contexto de ciclos da loja.")
    pol = consultar_politicas(ctx, StoreOnlyArgs(loja_id=ctx.loja_id))
    ctx.track_tool_call("consultar_politicas", {"loja_id": ctx.loja_id}, {"versao": pol["versao"]})

    open_info = consultar_pedidos_abertos(ctx, StoreOnlyArgs(loja_id=ctx.loja_id))
    ctx.track_tool_call("consultar_pedidos_abertos", {"loja_id": ctx.loja_id}, {"total": len(open_info["ciclos_abertos"])})
    focus = params.get("foco") or ["estoque", "cotacao", "comprador"]
    inv_report: InventoryReport | None = None
    src_report: SourcingReport | None = None
    pur_report: PurchasingReport | None = None

    completed_steps = set(ctx.checkpoint.get("completed_agents", []))
    if "estoque" in focus and "estoque" not in completed_steps:
        agents_used.append("estoque")
        inv_report = run_inventory_agent(ctx, provider, objective, params=params)
        ctx.checkpoint["inventario"] = inv_report.model_dump()
        ctx.checkpoint.setdefault("completed_agents", []).append("estoque")
        ctx.persist_checkpoint(etapa="coordenador:pos_estoque")
    elif "inventario" in ctx.checkpoint:
        inv_report = InventoryReport.model_validate(ctx.checkpoint["inventario"])

    should_source = "cotacao" in focus or (ctx.ciclo_id is not None and "comprador" in focus)
    if should_source and "cotacao" not in completed_steps:
        agents_used.append("cotacao")
        src_report = run_sourcing_agent(ctx, provider, objective, params=params)
        ctx.checkpoint["cotacao"] = src_report.model_dump()
        ctx.checkpoint.setdefault("completed_agents", []).append("cotacao")
        ctx.persist_checkpoint(etapa="coordenador:pos_cotacao")
    elif "cotacao" in ctx.checkpoint:
        src_report = SourcingReport.model_validate(ctx.checkpoint["cotacao"])

    has_eligible = bool(src_report and src_report.ofertas_elegiveis) or (ctx.ciclo_id is not None and "comprador" in focus)
    if "comprador" in focus and has_eligible and "comprador" not in completed_steps:
        agents_used.append("comprador")
        pur_report = run_purchasing_agent(ctx, provider, objective, params=params)
        ctx.checkpoint["comprador"] = pur_report.model_dump()
        ctx.checkpoint.setdefault("completed_agents", []).append("comprador")
        ctx.persist_checkpoint(etapa="coordenador:pos_comprador")
    elif "comprador" in ctx.checkpoint:
        pur_report = PurchasingReport.model_validate(ctx.checkpoint["comprador"])

    next_actions = []
    for rep in (inv_report, src_report):
        if rep:
            next_actions.extend(rep.proximas_acoes)
    if pur_report and pur_report.decisoes_aguardando_aprovacao:
        next_actions.append("Revisar proposta e aprovar manualmente antes de exportar pedidos.")

    needs_decision = bool(ctx.pendencies or (pur_report and pur_report.decisoes_aguardando_aprovacao))
    coord = CoordinatorReport(
        objetivo_interpretado=objective,
        loja_id=ctx.loja_id,
        ciclo_id=ctx.ciclo_id,
        parametros_utilizados=params,
        etapa_atual="concluida",
        agentes_acionados=list(dict.fromkeys(agents_used)),
        ferramentas_executadas=[t["ferramenta"] for t in ctx.executed_tools],
        resumo_execucao=(
            f"Execução em modo {provider.mode} para {ctx.loja_id}. "
            f"Agentes acionados: {', '.join(dict.fromkeys(agents_used)) or 'nenhum'}. "
            f"Pendências identificadas: {len(ctx.pendencies)}."
        ),
        inventario=inv_report,
        cotacao=src_report,
        compras=pur_report,
        pendencias=list(ctx.pendencies),
        proximas_acoes=list(dict.fromkeys(next_actions)),
        precisa_decisao_humana=needs_decision,
    )
    final_state = "aguardando_decisao" if needs_decision else "concluida"
    return coord.model_dump(), final_state


def execute_agent(
    db: Database,
    settings: Settings,
    *,
    agente_id: AgentId,
    objetivo: str,
    loja_id: StoreId | None = None,
    autor: str = "Comprador",
    ciclo_id: str | None = None,
    parametros: dict[str, Any] | None = None,
    limites: AutonomyLimits | None = None,
    idempotency_key: str | None = None,
    provider_override: ModelProvider | None = None,
) -> dict[str, Any]:
    context_store = None
    if ciclo_id:
        with db.transaction() as session:
            cycle = session.get(PurchaseCycle, ciclo_id)
            if cycle is None:
                raise Missing("Ciclo de compra não encontrado.")
            context_store = cycle.loja_id
    store, parsed_params, ambiguities = parse_objective(
        objetivo, loja_id, parametros, context_store=context_store,
    )
    if ambiguities or store is None:
        raise ObjectiveClarification(ambiguities)
    provider = resolve_provider(settings, provider_override)

    key_hash = None
    if idempotency_key:
        key_hash = hashlib.sha256(f"{store}:{agente_id}:{idempotency_key}".encode()).hexdigest()

    with db.transaction(write=True) as session:
        if key_hash:
            existing = session.scalar(select(AgentExecution).where(AgentExecution.chave_idempotencia == key_hash))
            if existing:
                original_cycle = (existing.estado_retomada or {}).get("ciclo_inicial_id", existing.ciclo_id)
                if (existing.objetivo != objetivo or existing.parametros != parsed_params
                    or original_cycle != ciclo_id or existing.autor != autor):
                    raise Conflict("Chave idempotente já utilizada com outros dados de execução.")
                events = list(session.scalars(
                    select(AgentExecutionEvent).where(AgentExecutionEvent.execucao_id == existing.id).order_by(AgentExecutionEvent.sequencia)
                ))
                return serialize_execution(existing, events)

        if ciclo_id:
            validate_cycle_scope(session, store, ciclo_id)

        pol_record = get_active_policy(session, store)
        policy = StorePolicySchema.model_validate(pol_record["parametros"])
        eff_limits = _effective_limits(policy, limites)

        exec_row = AgentExecution(
            id=new_id(),
            chave_idempotencia=key_hash,
            loja_id=store,
            ciclo_id=ciclo_id,
            agente_id=agente_id,
            objetivo=objetivo,
            estado="executando",
            modo_provedor=provider.mode,
            modelo=provider.model_name,
            etapa_atual="inicio",
            parametros=parsed_params,
            autor=autor,
        )
        session.add(exec_row)
        session.flush()
        exec_id = exec_row.id

    ctx = AgentContext(
        db=db,
        settings=settings,
        execution_id=exec_id,
        loja_id=store,
        autor=autor,
        policy=policy,
        limits=eff_limits,
        provider_mode=provider.mode,
        model=provider.model_name,
        ciclo_id=ciclo_id,
        checkpoint={
            "parametros": parsed_params,
            "completed_agents": [],
            "politica_versao": pol_record["versao"],
            "ciclo_inicial_id": ciclo_id,
            "limites": eff_limits.model_dump(),
        },
    )
    ctx.persist_checkpoint(
        estado="executando",
        etapa="inicio",
        event_type="inicio",
        event_agent=agente_id,
        event_message=f"Iniciada execução em modo {provider.mode} para {store}.",
        event_data={"objetivo": objetivo, "parametros": parsed_params},
    )

    return _run_and_finalize(ctx, provider, agente_id, objetivo, parsed_params)


def _run_and_finalize(
    ctx: AgentContext,
    provider: ModelProvider,
    agente_id: AgentId,
    objetivo: str,
    params: dict[str, Any],
) -> dict[str, Any]:
    try:
        output, final_state = _run_target_agent(ctx, provider, agente_id, objetivo, params)
        ctx.check_not_cancelled()
        ctx.persist_checkpoint(
            estado=final_state,
            etapa="concluida",
            resultado=output,
            event_type="conclusao",
            event_agent=agente_id,
            event_message=f"Execução finalizada com estado '{final_state}'.",
        )
    except ExecutionCancelled as err:
        ctx.persist_checkpoint(
            estado="cancelada",
            etapa="cancelada",
            motivo_interrupcao=str(err),
            event_type="cancelamento",
            event_agent=agente_id,
            event_message=str(err),
        )
    except LimitExceeded as err:
        ctx.persist_checkpoint(
            estado="interrompida",
            etapa="limite_atingido",
            motivo_interrupcao=str(err),
            event_type="limite",
            event_agent=agente_id,
            event_message=str(err),
        )
    except GuardrailViolation as err:
        ctx.persist_checkpoint(
            estado="falhou",
            etapa="bloqueio_seguranca",
            motivo_interrupcao=str(err),
            event_type="erro",
            event_agent=agente_id,
            event_message=str(err),
        )
    except Exception as err:
        ctx.persist_checkpoint(
            estado="falhou",
            etapa="erro",
            motivo_interrupcao=str(err),
            event_type="erro",
            event_agent=agente_id,
            event_message=f"Falha na execução: {err}",
        )

    with ctx.db.transaction() as session:
        row = session.get(AgentExecution, ctx.execution_id)
        events = list(session.scalars(
            select(AgentExecutionEvent).where(AgentExecutionEvent.execucao_id == ctx.execution_id).order_by(AgentExecutionEvent.sequencia)
        ))
        return serialize_execution(row, events)


def cancel_execution(db: Database, execution_id: str, autor: str) -> dict[str, Any]:
    with db.transaction(write=True) as session:
        row = session.get(AgentExecution, execution_id)
        if not row:
            raise Missing("Execução não encontrada.")
        if not row.cancelada and row.estado in {"pendente", "executando", "interrompida", "aguardando_decisao"}:
            row.cancelada = True
            row.estado = "cancelada"
            row.motivo_interrupcao = f"Cancelada por {autor}."
            row.concluido_em = now()
            max_seq = session.scalar(
                select(AgentExecutionEvent.sequencia)
                .where(AgentExecutionEvent.execucao_id == execution_id)
                .order_by(AgentExecutionEvent.sequencia.desc())
                .limit(1)
            ) or 0
            session.add(AgentExecutionEvent(
                id=new_id(),
                execucao_id=execution_id,
                sequencia=max_seq + 1,
                tipo="cancelamento",
                agente=row.agente_id,
                mensagem=row.motivo_interrupcao,
                dados={"autor": autor},
            ))
        session.flush()
        events = list(session.scalars(
            select(AgentExecutionEvent).where(AgentExecutionEvent.execucao_id == execution_id).order_by(AgentExecutionEvent.sequencia)
        ))
        return serialize_execution(row, events)


def resume_execution(
    db: Database,
    settings: Settings,
    execution_id: str,
    *,
    autor: str = "Comprador",
    limites: AutonomyLimits | None = None,
    provider_override: ModelProvider | None = None,
) -> dict[str, Any]:
    with db.transaction(write=True) as session:
        row = session.get(AgentExecution, execution_id)
        if not row:
            raise Missing("Execução não encontrada.")
        if row.estado == "cancelada":
            raise Conflict("Execução cancelada não pode ser retomada.")
        if row.estado == "executando":
            raise Conflict("A execução já está em andamento.")
        if row.estado == "concluida":
            events = list(session.scalars(
                select(AgentExecutionEvent).where(AgentExecutionEvent.execucao_id == execution_id).order_by(AgentExecutionEvent.sequencia)
            ))
            return serialize_execution(row, events)
        pol_record = get_active_policy(session, row.loja_id)
        policy = StorePolicySchema.model_validate(pol_record["parametros"])
        checkpoint = dict(row.estado_retomada or {"parametros": row.parametros, "completed_agents": []})
        if checkpoint.get("politica_versao", pol_record["versao"]) != pol_record["versao"]:
            raise Conflict("A política vigente mudou. Inicie uma nova execução com a política atual.")
        if limites is None and checkpoint.get("limites"):
            limites = AutonomyLimits.model_validate(checkpoint["limites"])
        eff_limits = _effective_limits(policy, limites)
        provider = resolve_provider(settings, provider_override)
        row.estado = "executando"
        row.cancelada = False
        row.motivo_interrupcao = None
        row.modo_provedor = provider.mode
        row.modelo = provider.model_name
        row.concluido_em = None
        ctx = AgentContext(
            db=db,
            settings=settings,
            execution_id=row.id,
            loja_id=row.loja_id,  # type: ignore[arg-type]
            autor=autor,
            policy=policy,
            limits=eff_limits,
            provider_mode=provider.mode,
            model=provider.model_name,
            ciclo_id=row.ciclo_id,
            started_at=time.monotonic(),
            executed_tools=list(row.ferramentas_executadas or []),
            evidences=list(row.evidencias_consultadas or []),
            pendencies=list(row.pendencias or []),
            checkpoint=checkpoint,
        )
        agente_id: AgentId = row.agente_id  # type: ignore[assignment]
        objetivo = row.objetivo
        params = dict(row.parametros or {})

    ctx.persist_checkpoint(
        estado="executando",
        etapa="retomada",
        event_type="retomada",
        event_agent=agente_id,
        event_message=f"Execução retomada por {autor}.",
    )
    return _run_and_finalize(ctx, provider, agente_id, objetivo, params)
