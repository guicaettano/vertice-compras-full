"""Rotas FastAPI para agentes de IA, assistente, execuções, memória e políticas."""
import json
from collections.abc import Iterator
from typing import Any
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import StreamingResponse
from sqlalchemy import select

from app import replenishment as operation
from app.agents.coordinator import (
    cancel_execution,
    execute_agent,
    resume_execution,
    serialize_execution,
)
from app.agents.memory import find_product_links, list_purchase_memory, list_supplier_memories
from app.agents.schemas import (
    AgentExecutionRequest,
    AgentId,
    AssistantRequest,
    ResumeExecutionRequest,
)
from app.agents.tools import INVENTORY_TOOLS, PURCHASING_TOOLS, SOURCING_TOOLS
from app.api.dependencies import database, local_replenishments, settings
from app.config import Settings
from app.models.database import Database
from app.models.entities import AgentExecution, AgentExecutionEvent, PurchaseCycle, Replenishment
from app.policies.evaluation import parse_policy_instruction, simulate_policy_impact
from app.policies.schema import (
    PolicyPublishInput,
    PolicySimulateInput,
    StoreId,
    StorePolicySchema,
)
from app.policies.service import (
    create_policy_draft,
    get_active_policy,
    list_policies,
    publish_policy,
)
from app.storage.repositories import Conflict, Missing
from app.workflows import purchase_cycle as flow

router = APIRouter(
    prefix="/api/compras/v1",
    tags=["Agentes de compras"],
    dependencies=[Depends(local_replenishments)],
)

AGENT_CATALOG: dict[str, dict[str, Any]] = {
    "coordenador": {
        "id": "coordenador",
        "nome": "Coordenador Vértice",
        "responsabilidade": "Interpreta objetivos em linguagem natural, recupera políticas e contexto do ciclo e coordena os agentes especializados.",
        "fontes_conectadas": ["Políticas da loja", "Ciclos de compra", "Estoque Operator (via Estoque)", "Rodadas e fornecedores"],
        "ferramentas": ["listar_lojas", "consultar_politicas", "consultar_estoque", "consultar_pedidos_abertos", "consultar_lista_compra", "listar_fornecedores", "consultar_ofertas_existentes", "identificar_ofertas_ausentes", "consultar_ofertas_elegiveis", "simular_cenarios", "criar_pendencia", "delegar_agente_estoque", "delegar_agente_cotacao", "delegar_agente_comprador"],
    },
    "estoque": {
        "id": "estoque",
        "nome": "Agente de Estoque",
        "responsabilidade": "Identifica rupturas, riscos e excessos, calcula necessidades determinísticas e prepara listas preliminares de reposição.",
        "fontes_conectadas": ["Estoque Operator (Supabase)", "R&R Motos / CCI", "R&R Autopeças / TagPlus", "Ciclos locais"],
        "ferramentas": [t.name for t in INVENTORY_TOOLS if "estoque" in t.allowed_agents],
    },
    "cotacao": {
        "id": "cotacao",
        "nome": "Agente de Cotação",
        "responsabilidade": "Organiza fornecedores, aproveita vínculos confirmados, verifica identidade/aplicação/embalagem e prepara solicitações sem envio automático.",
        "fontes_conectadas": ["Fornecedores cadastrados", "Tabelas CSV/XLSX", "PDFs de cotação", "Motor de matching", "Memória de produtos"],
        "ferramentas": [t.name for t in SOURCING_TOOLS if "cotacao" in t.allowed_agents],
    },
    "comprador": {
        "id": "comprador",
        "nome": "Agente Comprador",
        "responsabilidade": "Compara preços e condições, simula cenários (menor custo, equilibrado, mais rápido), valida orçamento/mínimos e prepara propostas para aprovação humana.",
        "fontes_conectadas": ["Otimizador comercial", "Memória de compras e preços", "Políticas da loja", "Validador financeiro"],
        "ferramentas": [t.name for t in PURCHASING_TOOLS if "comprador" in t.allowed_agents],
    },
}


def _provider_status(config: Settings) -> dict[str, Any]:
    from app.agents.runtime import resolve_provider

    provider = resolve_provider(config)
    return {
        "modo_provedor": provider.mode,
        "modelo": provider.model_name,
        "ia_configurada": provider.mode != "deterministico",
    }


def _agent_view(session, agent_id: str, config: Settings, loja_id: StoreId | None = None) -> dict[str, Any]:
    meta = AGENT_CATALOG[agent_id]
    query = select(AgentExecution).where(AgentExecution.agente_id == agent_id)
    if loja_id:
        query = query.where(AgentExecution.loja_id == loja_id)
    last_exec = session.scalar(query.order_by(AgentExecution.criado_em.desc()).limit(1))
    policy = get_active_policy(session, loja_id or "rr-motos")
    return {
        **meta,
        "provedor": _provider_status(config),
        "estado_atual": last_exec.estado if last_exec else "ocioso",
        "ultima_execucao": serialize_execution(last_exec) if last_exec else None,
        "pendencias_abertas": len(last_exec.pendencias) if last_exec else 0,
        "permissoes": policy["parametros"]["permissoes_agentes"],
        "limites_autonomia": policy["parametros"]["limites_autonomia"],
    }


@router.get("/agentes")
def list_agents(
    db: Database = Depends(database),
    config: Settings = Depends(settings),
    loja_id: StoreId | None = None,
) -> dict[str, Any]:
    with db.transaction() as session:
        agents = [_agent_view(session, aid, config, loja_id) for aid in ("estoque", "cotacao", "comprador", "coordenador")]
    return {"provedor": _provider_status(config), "agentes": agents}


@router.get("/agentes/execucoes")
def list_agent_executions(
    db: Database = Depends(database),
    loja_id: StoreId | None = None,
    agente_id: AgentId | None = None,
    limite: int = Query(50, ge=1, le=200),
) -> list[dict[str, Any]]:
    with db.transaction() as session:
        query = select(AgentExecution).order_by(AgentExecution.criado_em.desc()).limit(limite)
        if loja_id:
            query = query.where(AgentExecution.loja_id == loja_id)
        if agente_id:
            query = query.where(AgentExecution.agente_id == agente_id)
        return [serialize_execution(row) for row in session.scalars(query)]


@router.get("/agentes/execucoes/{execution_id}")
def get_agent_execution(execution_id: UUID, db: Database = Depends(database)) -> dict[str, Any]:
    with db.transaction() as session:
        row = session.get(AgentExecution, execution_id.hex)
        if not row:
            raise Missing("Execução de agente não encontrada.")
        events = list(session.scalars(
            select(AgentExecutionEvent)
            .where(AgentExecutionEvent.execucao_id == row.id)
            .order_by(AgentExecutionEvent.sequencia)
        ))
        return serialize_execution(row, events)


@router.get("/agentes/execucoes/{execution_id}/eventos")
@router.get("/execucoes/{execution_id}/eventos")
def list_execution_events(execution_id: UUID, db: Database = Depends(database)) -> list[dict[str, Any]]:
    with db.transaction() as session:
        row = session.get(AgentExecution, execution_id.hex)
        if not row:
            raise Missing("Execução de agente não encontrada.")
        events = session.scalars(
            select(AgentExecutionEvent)
            .where(AgentExecutionEvent.execucao_id == row.id)
            .order_by(AgentExecutionEvent.sequencia)
        )
        return [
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


@router.get("/agentes/execucoes/{execution_id}/stream")
def stream_execution_events(execution_id: UUID, db: Database = Depends(database)) -> StreamingResponse:
    with db.transaction() as session:
        row = session.get(AgentExecution, execution_id.hex)
        if not row:
            raise Missing("Execução de agente não encontrada.")
        events = list(session.scalars(
            select(AgentExecutionEvent)
            .where(AgentExecutionEvent.execucao_id == row.id)
            .order_by(AgentExecutionEvent.sequencia)
        ))
        summary = serialize_execution(row, events)

    def iter_sse() -> Iterator[str]:
        for ev in summary.get("eventos", []):
            yield f"event: {ev['tipo']}\ndata: {json.dumps(ev, ensure_ascii=False)}\n\n"
        yield f"event: estado\ndata: {json.dumps({'id': summary['id'], 'estado': summary['estado']}, ensure_ascii=False)}\n\n"

    return StreamingResponse(iter_sse(), media_type="text/event-stream", headers={"Cache-Control": "no-store"})


@router.post("/agentes/execucoes/{execution_id}/cancelar")
@router.post("/execucoes/{execution_id}/cancelar")
def cancel_agent_execution(
    execution_id: UUID,
    payload: ResumeExecutionRequest | None = None,
    db: Database = Depends(database),
) -> dict[str, Any]:
    actor = payload.autor if payload else "Comprador"
    return cancel_execution(db, execution_id.hex, actor)


@router.post("/agentes/execucoes/{execution_id}/retomar")
@router.post("/execucoes/{execution_id}/retomar")
def resume_agent_execution(
    execution_id: UUID,
    payload: ResumeExecutionRequest | None = None,
    db: Database = Depends(database),
    config: Settings = Depends(settings),
) -> dict[str, Any]:
    actor = payload.autor if payload else "Comprador"
    return resume_execution(db, config, execution_id.hex, autor=actor)


@router.get("/agentes/{agent_id}")
def get_agent(
    agent_id: AgentId,
    db: Database = Depends(database),
    config: Settings = Depends(settings),
    loja_id: StoreId | None = None,
) -> dict[str, Any]:
    with db.transaction() as session:
        return _agent_view(session, agent_id, config, loja_id)


@router.post("/agentes/{agent_id}/executar", status_code=201)
def run_agent(
    agent_id: AgentId,
    payload: AgentExecutionRequest,
    db: Database = Depends(database),
    config: Settings = Depends(settings),
) -> dict[str, Any]:
    return execute_agent(
        db,
        config,
        agente_id=agent_id,
        objetivo=payload.objetivo,
        loja_id=payload.loja_id,
        autor=payload.autor,
        ciclo_id=payload.ciclo_id,
        parametros=payload.parametros,
        limites=payload.limites,
        idempotency_key=payload.idempotency_key,
    )


@router.post("/assistente", status_code=201)
def run_assistant(
    payload: AssistantRequest,
    db: Database = Depends(database),
    config: Settings = Depends(settings),
) -> dict[str, Any]:
    return execute_agent(
        db,
        config,
        agente_id="coordenador",
        objetivo=payload.objetivo,
        loja_id=payload.loja_id,
        autor=payload.autor,
        ciclo_id=payload.ciclo_id,
        parametros=payload.parametros,
        limites=payload.limites,
        idempotency_key=payload.idempotency_key,
    )


@router.get("/politicas")
def get_policies(db: Database = Depends(database), loja_id: StoreId | None = None) -> dict[str, Any]:
    with db.transaction() as session:
        versions = list_policies(session, loja_id)
        active = (
            {loja_id: get_active_policy(session, loja_id)}
            if loja_id
            else {store: get_active_policy(session, store) for store in ("rr-motos", "rr-autopecas")}
        )
    return {"vigentes": active, "versoes": versions}


@router.post("/politicas/avaliar")
def evaluate_and_draft_policy(payload: PolicySimulateInput, db: Database = Depends(database)) -> dict[str, Any]:
    with db.transaction(write=True) as session:
        current = get_active_policy(session, payload.loja_id)
        base_schema = StorePolicySchema.model_validate(current["parametros"])
        interpretations: list[str] = []
        ambiguities: list[str] = []
        if payload.instrucao:
            proposed, interpretations, ambiguities = parse_policy_instruction(
                payload.loja_id, payload.instrucao, base_schema,
            )
        else:
            merged = {**base_schema.model_dump(), **(payload.parametros or {}), "loja_id": payload.loja_id}
            proposed = StorePolicySchema.model_validate(merged)

        impact = simulate_policy_impact(base_schema, proposed, payload.leituras_exemplo)
        draft = None
        if payload.salvar_rascunho:
            draft = create_policy_draft(
                session, payload.loja_id, proposed, payload.autor, payload.instrucao,
            )
    return {
        "politica_vigente": current,
        "politica_proposta": proposed.model_dump(mode="json"),
        "interpretacoes": interpretations,
        "ambiguidades": ambiguities,
        "simulacao_impacto": impact,
        "rascunho": draft,
        "requer_confirmacao_humana": True,
    }


@router.post("/politicas/{policy_id}/publicar")
def publish_policy_route(
    policy_id: UUID,
    payload: PolicyPublishInput,
    db: Database = Depends(database),
) -> dict[str, Any]:
    if not payload.confirmado:
        raise Conflict("Confirmação humana obrigatória para publicar política.")
    with db.transaction(write=True) as session:
        return publish_policy(session, policy_id.hex, payload.aprovador, payload.nota)


@router.get("/memoria/produtos")
def get_product_memory(
    db: Database = Depends(database),
    loja_id: StoreId = "rr-motos",
    sku: str | None = None,
) -> list[dict[str, Any]]:
    with db.transaction() as session:
        return find_product_links(session, loja_id=loja_id, sku_interno=sku, incluir_expirados=True)


@router.get("/memoria/fornecedores")
def get_supplier_memory_route(
    db: Database = Depends(database),
    loja_id: StoreId = "rr-motos",
) -> list[dict[str, Any]]:
    with db.transaction() as session:
        return list_supplier_memories(session, loja_id=loja_id)


@router.get("/memoria/compras")
def get_purchase_memory_route(
    db: Database = Depends(database),
    loja_id: StoreId = "rr-motos",
    sku: str | None = None,
) -> list[dict[str, Any]]:
    with db.transaction() as session:
        return list_purchase_memory(session, loja_id=loja_id, sku_interno=sku)


@router.get("/visao-geral")
def overview(
    db: Database = Depends(database),
    config: Settings = Depends(settings),
    loja_id: StoreId | None = None,
) -> dict[str, Any]:
    with db.transaction() as session:
        query = select(PurchaseCycle).order_by(PurchaseCycle.criado_em.desc())
        if loja_id:
            query = query.where(PurchaseCycle.loja_id == loja_id)
        cycles = list(session.scalars(query))

        rupturas = 0
        necessidades = 0
        valor_planejado_centavos = 0
        compras_andamento = 0
        pendencias_abertas: list[dict[str, Any]] = []

        for cycle in cycles:
            req = session.get(Replenishment, cycle.reposicao_id) if cycle.reposicao_id else None
            status = req.status if req else "em_revisao"
            if status != operation.ENTREGUE:
                compras_andamento += 1
            state = flow.current(session, cycle)
            for row in state.get("linhas", []):
                if row.get("quantidade", 0) > 0:
                    necessidades += 1
                    if int(row.get("saldo", 0) or 0) <= 0:
                        rupturas += 1
            cenario = state.get("cenario") or {}
            if cenario.get("conhecido"):
                from app.planning.cycle import cents

                valor_planejado_centavos += cents(cenario["conhecido"]) or 0
            for dec in state.get("decisoes", []):
                if dec.get("estado") == "aberta":
                    pendencias_abertas.append({**dec, "ciclo_id": cycle.id, "loja_id": cycle.loja_id})

        exec_query = select(AgentExecution).order_by(AgentExecution.criado_em.desc()).limit(10)
        if loja_id:
            exec_query = exec_query.where(AgentExecution.loja_id == loja_id)
        recent_execs = [serialize_execution(r) for r in session.scalars(exec_query)]

    return {
        "provedor": _provider_status(config),
        "metricas": {
            "produtos_em_ruptura": rupturas,
            "necessidades_reposicao": necessidades,
            "valor_planejado_centavos": valor_planejado_centavos,
            "economia_estimada_centavos": None,
            "compras_em_andamento": compras_andamento,
            "pendencias_abertas": len(pendencias_abertas),
        },
        "pendencias": pendencias_abertas[:100],
        "atividade_recente": recent_execs,
    }
