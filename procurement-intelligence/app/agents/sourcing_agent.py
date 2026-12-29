"""Agente de Cotação (Phase 5): organiza fornecedores, ofertas, identidade e lacunas."""
from typing import Any

from .context import AgentContext
from .guardrails import GuardrailViolation, ensure_tool_allowed
from .instructions import SOURCING_INSTRUCTIONS
from .runtime import AgentRunner, ModelProvider
from .schemas import SourcingReport
from .tools.sourcing import SOURCING_TOOLS

TOOLS = {tool.name: tool for tool in SOURCING_TOOLS if "cotacao" in tool.allowed_agents}


def run_sourcing_agent(
    ctx: AgentContext,
    provider: ModelProvider,
    objective: str,
    *,
    params: dict[str, Any] | None = None,
) -> SourcingReport:
    if provider.mode != "deterministico":
        runner = AgentRunner(provider)
        prompt = (
            f"Loja: {ctx.loja_id}\nCiclo atual: {ctx.ciclo_id or 'nenhum'}\n"
            f"Objetivo: {objective}\nParâmetros: {params or {}}\n"
            "Verifique a lista, fornecedores, ofertas existentes, identidades/embalagens e lacunas."
        )
        return runner.run(
            ctx=ctx,
            agent_id="cotacao",
            instructions=SOURCING_INSTRUCTIONS,
            prompt=prompt,
            tools=SOURCING_TOOLS,
            output_schema=SourcingReport,
        )

    def call(name: str, **args: Any):
        return TOOLS[name].execute(ctx, {"loja_id": ctx.loja_id, **args})

    params = params or {}
    ctx.persist_checkpoint(etapa="cotacao:analise", event_type="etapa", event_agent="cotacao", event_message="Analisando lista de compra, fornecedores e ofertas.")
    suppliers_res = call("listar_fornecedores")
    if not ctx.ciclo_id:
        return SourcingReport(
            loja=ctx.loja_id,
            ciclo_id=None,
            fornecedores_consultados=suppliers_res["fornecedores"],
            evidencias=[e["detalhe"] for e in ctx.evidences],
            pendencias=[{"tipo": "sem_ciclo", "motivo": "Nenhum ciclo de compra criado para cotar."}],
            proximas_acoes=["Gerar ou selecionar um ciclo de compra com itens positivos antes de cotar."],
        )

    purchase_list = call("consultar_lista_compra", ciclo_id=ctx.ciclo_id)
    skus = [item["sku"] for item in purchase_list["itens"]]
    for start in range(0, len(skus), 200):
        call("localizar_codigos_fornecedor", skus=skus[start:start + 200], ciclo_id=ctx.ciclo_id)
    existing = call("consultar_ofertas_existentes", ciclo_id=ctx.ciclo_id)
    gaps = call("identificar_ofertas_ausentes", ciclo_id=ctx.ciclo_id)

    if (params.get("consultar_portal") or "portal" in objective.casefold()) and gaps["itens_sem_oferta"]:
        for start in range(0, len(gaps["itens_sem_oferta"]), 50):
            call("consultar_portal_autorizado", skus=gaps["itens_sem_oferta"][start:start + 50])

    drafts = []
    if (gaps["itens_sem_oferta"] or gaps["itens_oferta_unica"]) and suppliers_res["fornecedores"]:
        try:
            ensure_tool_allowed("preparar_solicitacao_cotacao", ctx.policy)
        except GuardrailViolation as err:
            ctx.add_pendency(err.code, str(err))
        else:
            preferred = {name.casefold() for name in params.get("fornecedores_preferenciais") or []}
            candidates = sorted(
                suppliers_res["fornecedores"],
                key=lambda row: row["cnpj"] not in preferred and row["nome"].casefold() not in preferred,
            )
            target_cnpjs = [row["cnpj"] for row in candidates[:ctx.policy.meta_fornecedores_por_item]]
            drafts = call("preparar_solicitacao_cotacao", ciclo_id=ctx.ciclo_id, fornecedores_cnpj=target_cnpjs)["rascunhos"]

    eligible = [o for o in existing["ofertas"] if o.get("status") == "elegivel"]
    in_review = [o for o in existing["ofertas"] if o.get("status") != "elegivel"]
    next_actions = []
    if gaps["itens_sem_oferta"]:
        next_actions.append(f"Solicitar cotações para {len(gaps['itens_sem_oferta'])} item(ns) sem oferta.")
    if in_review:
        next_actions.append(f"Conferir {len(in_review)} oferta(s) pendente(s) na Central de Decisões.")
    if eligible:
        next_actions.append("Encaminhar ofertas elegíveis ao Agente Comprador para simulação e proposta.")

    return SourcingReport(
        loja=ctx.loja_id,
        ciclo_id=ctx.ciclo_id,
        fornecedores_consultados=suppliers_res["fornecedores"],
        ofertas_elegiveis=eligible,
        ofertas_em_revisao=in_review,
        itens_oferta_unica=gaps["itens_oferta_unica"],
        itens_sem_oferta=gaps["itens_sem_oferta"],
        rascunhos_solicitacao=drafts,
        evidencias=[e["detalhe"] for e in ctx.evidences],
        pendencias=list(ctx.pendencies),
        proximas_acoes=next_actions,
    )
