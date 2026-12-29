"""Agente Comprador (Phase 6): simula cenários, valida orçamento/mínimos e prepara proposta."""
from decimal import Decimal
from typing import Any

from .context import AgentContext
from .guardrails import GuardrailViolation, ensure_tool_allowed
from .instructions import PURCHASING_INSTRUCTIONS
from .runtime import AgentRunner, ModelProvider
from .schemas import PurchasingReport
from .tools.purchasing import PURCHASING_TOOLS

TOOLS = {tool.name: tool for tool in PURCHASING_TOOLS if "comprador" in tool.allowed_agents}


def _cents_from_str(value: str | None) -> int | None:
    if value is None:
        return None
    return int((Decimal(str(value)) * 100).to_integral_value())


def run_purchasing_agent(
    ctx: AgentContext,
    provider: ModelProvider,
    objective: str,
    *,
    params: dict[str, Any] | None = None,
) -> PurchasingReport:
    if provider.mode != "deterministico":
        runner = AgentRunner(provider)
        prompt = (
            f"Loja: {ctx.loja_id}\nCiclo atual: {ctx.ciclo_id or 'nenhum'}\n"
            f"Objetivo: {objective}\nParâmetros: {params or {}}\n"
            "Compare ofertas, simule cenários, valide orçamento/mínimos e prepare rascunhos de pedido/proposta."
        )
        return runner.run(
            ctx=ctx,
            agent_id="comprador",
            instructions=PURCHASING_INSTRUCTIONS,
            prompt=prompt,
            tools=PURCHASING_TOOLS,
            output_schema=PurchasingReport,
        )

    def call(name: str, **args: Any):
        return TOOLS[name].execute(ctx, {"loja_id": ctx.loja_id, "ciclo_id": ctx.ciclo_id, **args})

    params = params or {}
    ctx.checkpoint.setdefault("parametros", params)
    ctx.persist_checkpoint(etapa="comprador:analise", event_type="etapa", event_agent="comprador", event_message="Simulando cenários comerciais e validando restrições.")
    if not ctx.ciclo_id:
        return PurchasingReport(
            loja=ctx.loja_id,
            ciclo_id=None,
            justificativa_comercial="Nenhum ciclo de compra ativo para distribuição comercial.",
            pendencias=[{"tipo": "sem_ciclo", "motivo": "Crie ou selecione um ciclo com ofertas antes de simular compras."}],
        )

    eligible = call("consultar_ofertas_elegiveis")
    if not eligible["ofertas"]:
        return PurchasingReport(
            loja=ctx.loja_id,
            ciclo_id=ctx.ciclo_id,
            justificativa_comercial="Nenhuma oferta elegível encontrada no ciclo atual.",
            pendencias=list(ctx.pendencies) or [{"tipo": "sem_ofertas_elegiveis", "motivo": "Aguardando ofertas elegíveis para otimizar pedidos."}],
            evidencias=[e["detalhe"] for e in ctx.evidences],
        )

    call("comparar_precos")
    call("consultar_condicoes_comerciais")
    call("verificar_pedidos_minimos")
    try:
        ensure_tool_allowed("simular_cenarios", ctx.policy)
    except GuardrailViolation as err:
        ctx.add_pendency(err.code, str(err))
        return PurchasingReport(
            loja=ctx.loja_id, ciclo_id=ctx.ciclo_id, justificativa_comercial=str(err),
            evidencias=[e["detalhe"] for e in ctx.evidences], pendencias=list(ctx.pendencies),
        )

    budget_reais = params.get("orcamento_reais")
    partial = params.get("permitir_compra_parcial")
    sim = call("simular_cenarios", orcamento_reais=budget_reais, permitir_compra_parcial=partial)
    val = call("validar_orcamento", orcamento_reais=budget_reais, permitir_compra_parcial=False)
    alternatives = list(sim.get("cenarios", []))
    if any("orçamento" in text.casefold() for text in val.get("bloqueios", [])):
        if ctx.policy.permitir_compra_parcial and partial is not False:
            val = call("redistribuir_compra", orcamento_reais=budget_reais, permitir_compra_parcial=True)
            alternatives.append({"objetivo": "parcial_no_orcamento", "resumo": val})
        if val.get("bloqueios"):
            ctx.add_pendency("orcamento_insuficiente", "Conferir as prioridades e o orçamento antes de preparar a proposta.")
    for block in val.get("bloqueios", []):
        ctx.add_pendency("bloqueio_comercial", block)

    opps = call("identificar_oportunidades_negociacao")
    negotiation_drafts = opps["oportunidades"][:3] if "negoci" in objective.casefold() else []
    for opp in negotiation_drafts:
        item_row = next((o for o in eligible["ofertas"] if o["sku"] == opp["sku"] and o["cnpj"] == opp["cnpj"]), None)
        if item_row:
            call(
                "preparar_negociacao",
                fornecedor_cnpj=opp["cnpj"],
                sku=opp["sku"],
                quantidade=max(1, int(item_row.get("saldo") or 1)),
                descricao=item_row.get("descricao") or opp["sku"],
                motivo=opp["motivo"],
            )

    drafts = []
    proposal_res = {}
    if val.get("pedidos") and not val.get("bloqueios"):
        drafts = call("gerar_rascunho_pedido")["rascunhos_pedido"]
        proposal_res = call("preparar_proposta")
    justification = (
        f"Distribuição calculada com {len(val.get('pedidos', []))} pedido(s) e "
        f"total conhecido de R$ {val.get('conhecido') or val.get('total') or '0.00'}."
    )
    if val.get("bloqueios"):
        justification += " A proposta depende da revisão dos bloqueios comerciais."

    served_count = len({item["sku"] for order in val.get("pedidos", []) for item in order["itens"]})
    pending_costs = []
    if val.get("total") is None and val.get("pedidos"):
        pending_costs.append("Frete ou despesas adicionais pendentes de confirmação em pelo menos um fornecedor.")
    for alt in val.get("alternativas_pendentes", []):
        pending_costs.append(f"SKU {alt['sku']} em {alt['cnpj']}: pendente {', '.join(alt['custos_pendentes'])}.")

    return PurchasingReport(
        loja=ctx.loja_id,
        ciclo_id=ctx.ciclo_id,
        cenario_recomendado=val,
        justificativa_comercial=justification,
        alternativas=alternatives,
        custo_total_conhecido_centavos=_cents_from_str(val.get("conhecido") or val.get("total")),
        custos_pendentes=pending_costs,
        economia_estimada_centavos=None,
        produtos_atendidos=served_count,
        produtos_nao_atendidos=val.get("faltas", []),
        pedidos_por_fornecedor=drafts,
        decisoes_aguardando_aprovacao=[
            {"tipo": "aprovar_proposta", "proposta_id": proposal_res["proposta_id"], "bloqueios": []}
        ] if proposal_res.get("proposta_id") else [],
        evidencias=[e["detalhe"] for e in ctx.evidences],
        pendencias=list(ctx.pendencies),
    )
