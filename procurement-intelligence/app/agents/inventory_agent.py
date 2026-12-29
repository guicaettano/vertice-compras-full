"""Agente de Estoque (Phase 4): analisa demanda, rupturas, excessos e prepara lista preliminar."""
from typing import Any

from app.workflows.purchase_cycle import Line

from .context import AgentContext
from .guardrails import GuardrailViolation, ensure_tool_allowed
from .instructions import INVENTORY_INSTRUCTIONS
from .runtime import AgentRunner, ModelProvider
from .schemas import InventoryReport
from .tools.inventory import INVENTORY_TOOLS

TOOLS = {tool.name: tool for tool in INVENTORY_TOOLS if "estoque" in tool.allowed_agents}


def run_inventory_agent(
    ctx: AgentContext,
    provider: ModelProvider,
    objective: str,
    *,
    params: dict[str, Any] | None = None,
) -> InventoryReport:
    params = params or {}
    for name, value in params.items():
        if name != "itens":
            ctx.checkpoint.setdefault("parametros", {}).setdefault(name, value)
    if provider.mode != "deterministico":
        runner = AgentRunner(provider)
        prompt = (
            f"Loja: {ctx.loja_id}\nCiclo atual: {ctx.ciclo_id or 'nenhum'}\n"
            f"Objetivo: {objective}\nParâmetros: {params or {}}\n"
            "Analise estoque, vendas, pedidos abertos e calcule necessidades usando as ferramentas."
        )
        return runner.run(
            ctx=ctx,
            agent_id="estoque",
            instructions=INVENTORY_INSTRUCTIONS,
            prompt=prompt,
            tools=INVENTORY_TOOLS,
            output_schema=InventoryReport,
        )

    def call(name: str, **args: Any):
        return TOOLS[name].execute(ctx, {"loja_id": ctx.loja_id, **args})

    ctx.persist_checkpoint(etapa="estoque:politica", event_type="etapa", event_agent="estoque", event_message="Consultando política e pedidos abertos da loja.")
    call("consultar_politicas")
    call("consultar_pedidos_abertos")
    horizon_days = params.get("horizonte_dias") or ctx.policy.cobertura_desejada_dias
    sales_days = params.get("janela_vendas_dias") or ctx.policy.janela_vendas_dias
    if ctx.loja_id == "rr-motos":
        direct_configured = ctx.settings.cci_connector_dir or ctx.settings.cci_env_file
    else:
        direct_configured = ctx.settings.tagplus_access_token or ctx.settings.tagplus_credential_source_env_file
    if (direct_configured and not ctx.ciclo_id and not params.get("itens") and not params.get("categorias")
            and not params.get("marcas") and not ctx.policy.marcas_permitidas):
        try:
            direct = call("analisar_erp_direto", dias=sales_days, cobertura_dias=horizon_days,
                          seguranca_dias=params.get("estoque_seguranca_dias"),
                          orcamento_reais=params.get("orcamento_reais"),
                          permitir_compra_parcial=params.get("permitir_compra_parcial"))
        except GuardrailViolation as error:
            ctx.add_pendency(error.code, str(error))
            direct = {}
        return InventoryReport(
            loja=ctx.loja_id, periodo_analisado=f"{sales_days} dias de vendas",
            produtos_analisados=direct.get("produtos_analisados", 0),
            quantidades_sugeridas=direct.get("quantidades_sugeridas", []), ciclo_id=direct.get("ciclo_id"),
            evidencias=[entry["detalhe"] for entry in ctx.evidences], pendencias=list(ctx.pendencies),
            proximas_acoes=["Revise a lista salva no Histórico."] if direct.get("ciclo_id") else [],
        )
    stock_data = call("consultar_estoque", ciclo_id=ctx.ciclo_id, itens=params.get("itens"))

    items = list(stock_data.get("itens", []))
    sales = {}
    mode = "manual"
    if stock_data.get("erp_disponivel"):
        ctx.add_pendency(
            "reservas_erp_nao_verificadas",
            "Confira se o saldo do catálogo já desconta as reservas antes de confirmar a lista.",
        )
        sales = call("consultar_vendas", dias=sales_days)
        call("consultar_devolucoes", dias=sales_days)
    erp_rows = {row["sku"]: row for row in items if row.get("erp_external_id")}
    if not ctx.ciclo_id and not any(row.get("alvo") is not None for row in items):
        recommendations = call("consultar_recomendacoes")
        if recommendations.get("erp_disponivel"):
            items = recommendations["itens"]
            mode = "erp"
            if params.get("horizonte_dias") is not None or params.get("estoque_seguranca_dias") is not None:
                ctx.add_pendency(
                    "horizonte_recomendacao_nao_verificado",
                    "Confirme se o alvo recomendado pelo ERP atende à cobertura e à segurança solicitadas.",
                )

    if sales.get("vendas_liquidas_por_produto"):
        for item in items:
            catalog_row = erp_rows.get(item["sku"], {})
            movement = sales["vendas_liquidas_por_produto"].get(catalog_row.get("erp_external_id"))
            if movement and movement["unidade"] == item.get("unidade"):
                item["vendas_janela"] = movement["quantidade"]

    for field, selected in (
        ("categoria", params.get("categorias")),
        ("marca", params.get("marcas")),
        ("marca", ctx.policy.marcas_permitidas),
    ):
        if selected and not ctx.ciclo_id:
            allowed = {value.casefold() for value in selected}
            if any(not item.get(field) for item in items):
                ctx.add_pendency(
                    "filtro_catalogo_incompleto",
                    f"Produtos sem {field} cadastrado precisam de conferência para aplicar o filtro.",
                    campo=field,
                )
            items = [item for item in items if str(item.get(field) or "").casefold() in allowed]

    reading = {"ciclo_id": ctx.ciclo_id} if ctx.ciclo_id else {"itens": items}
    rupture_info = call("identificar_rupturas", **reading)
    if not sales and rupture_info["investigar_disponibilidade"]:
        call("consultar_vendas", dias=sales_days)
        call("consultar_devolucoes", dias=sales_days)

    excess_info = call("identificar_excesso", **reading)
    needs_info = call("calcular_necessidades", **reading)

    needs = needs_info["necessidades"]
    created_cycle_id = ctx.ciclo_id
    positive = [row for row in needs if row["quantidade"] > 0]
    plan = ctx.verified_restock_demand
    review_only = mode == "erp" and plan is not None and plan.has_recommendations and not ctx.verified_inventory_lines
    if not created_cycle_id and (positive or review_only):
        try:
            ensure_tool_allowed("criar_lista_preliminar", ctx.policy)
        except GuardrailViolation as err:
            ctx.add_pendency(err.code, str(err))
        else:
            if all(all(row.get(field) is not None for field in ("sku", "descricao", "unidade", "saldo", "alvo"))
                   for row in positive):
                result = call(
                    "criar_lista_preliminar",
                    modo=mode,
                    orcamento_reais=params.get("orcamento_reais"),
                    permitir_compra_parcial=params.get("permitir_compra_parcial"),
                    linhas=[
                        {field: row[field] for field in Line.model_fields if row.get(field) is not None}
                        for row in positive
                    ],
                )
                created_cycle_id = result["ciclo"]["id"]
            else:
                ctx.add_pendency("dados_lista_incompletos", "Conferir cadastro e unidade antes de preparar a lista.")

    next_actions = []
    if created_cycle_id and review_only:
        next_actions.append("Abra o ciclo no Histórico, confira as pendências e corrija os cadastros no ERP antes de puxar outra demanda.")
    elif not items and mode != "erp":
        next_actions.append("Importar planilha de estoque ou configurar acesso ao Estoque Operator para esta loja.")
    elif created_cycle_id:
        next_actions.append(f"Revisar e encaminhar o ciclo {created_cycle_id} ao Agente de Cotação.")

    return InventoryReport(
        loja=ctx.loja_id,
        periodo_analisado=f"{horizon_days} dias (janela base {sales_days} dias)",
        produtos_analisados=len(items),
        produtos_em_ruptura=rupture_info["rupturas"],
        produtos_em_risco=rupture_info["em_risco"],
        produtos_com_excesso=excess_info["itens_com_excesso"],
        quantidades_sugeridas=[{"sku": r.get("sku"), "quantidade": r["quantidade"]} for r in needs if r["quantidade"] > 0],
        necessidades_priorizadas=needs,
        valor_estimado_centavos=needs_info["valor_estimado_centavos"] if items else None,
        ciclo_id=created_cycle_id,
        evidencias=[e["detalhe"] for e in ctx.evidences],
        pendencias=list(ctx.pendencies),
        proximas_acoes=next_actions,
    )
