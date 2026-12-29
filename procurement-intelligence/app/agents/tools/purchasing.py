"""Ferramentas do Agente Comprador (Phase 6). Reutiliza planning/ e workflows/proposals.py."""
from datetime import datetime
from decimal import Decimal
from typing import Any
from zoneinfo import ZoneInfo

from pydantic import Field

from app.planning.cycle import allocate, cents, reais
from app import replenishment as operation
from app.planning.scenarios import Delivery, Line, Offer, Scenario, invoice, simulate
from app.policies.schema import StoreId
from app.workflows import proposals as wf_proposals, purchase_cycle as flow
from app.agents.context import AgentContext
from app.agents.guardrails import validate_proposal_guardrails, validate_store_scope
from app.agents.memory import list_purchase_memory, record_purchase_memory
from app.agents.runtime import AgentTool
from app.agents.schemas import StrictModel


class CycleQueryArgs(StrictModel):
    loja_id: StoreId | None = None
    ciclo_id: str | None = None


class PriceHistoryArgs(StrictModel):
    loja_id: StoreId | None = None
    sku: str | None = None
    fornecedor_cnpj: str | None = None


class SimulateScenariosArgs(StrictModel):
    loja_id: StoreId | None = None
    ciclo_id: str | None = None
    orcamento_reais: str | None = None
    permitir_compra_parcial: bool | None = None
    tolerancia_bps: int | None = Field(default=None, ge=0, le=10_000)
    excluir_fornecedores: list[str] = Field(default_factory=list)


class TotalCostArgs(StrictModel):
    loja_id: StoreId | None = None
    fornecedor: str
    itens: list[dict[str, Any]]
    frete_centavos: int | None = None
    outros_custos_centavos: int | None = None
    minimo_centavos: int = 0
    desconto_a_partir_centavos: int | None = None
    desconto_centavos: int = 0


class NegotiationArgs(StrictModel):
    loja_id: StoreId | None = None
    ciclo_id: str | None = None
    fornecedor_cnpj: str
    sku: str
    quantidade: int = Field(ge=1)
    descricao: str
    motivo: str


class ProposalArgs(StrictModel):
    loja_id: StoreId | None = None
    ciclo_id: str | None = None
    motivo: str | None = None


def _load_cycle(session, ctx: AgentContext, loja_id: str | None, ciclo_id: str | None):
    target = validate_store_scope(ctx.loja_id, loja_id)
    cid = ciclo_id or ctx.ciclo_id
    if not cid:
        raise ValueError("Ciclo de compra não especificado.")
    cycle = ctx.require_cycle(session, cid)
    return target, cycle, flow.current(session, cycle)


def _commercial_bounds(
    ctx: AgentContext, cycle, args: SimulateScenariosArgs | None = None,
) -> tuple[int | None, bool]:
    params = ctx.checkpoint.get("parametros", {})
    budgets = [value for value in (
        cents(cycle.leitura.get("orcamento")),
        ctx.policy.orcamento_centavos,
        cents(params.get("orcamento_reais")),
        cents(args.orcamento_reais) if args else None,
    ) if value is not None]
    partial = (
        ctx.policy.permitir_compra_parcial
        and bool(cycle.leitura.get("permitir_compra_parcial", False))
        and params.get("permitir_compra_parcial", True)
        and (args is None or args.permitir_compra_parcial is not False)
    )
    return (min(budgets) if budgets else None), partial


def _eligible_offers(state: dict[str, Any], excluded_cnpjs: set[str] | None = None) -> list[dict[str, Any]]:
    rejected = {d["id"] for d in state.get("decisoes", []) if d.get("estado") == "recusada"}
    excluded = excluded_cnpjs or set()
    return [
        offer for offer in state.get("ofertas", [])
        if offer.get("status") == "elegivel" and offer.get("id") not in rejected and offer.get("cnpj") not in excluded
    ]


def consultar_ofertas_elegiveis(ctx: AgentContext, args: CycleQueryArgs) -> dict[str, Any]:
    with ctx.db.transaction() as session:
        _, cycle, state = _load_cycle(session, ctx, args.loja_id, args.ciclo_id)
    eligible = _eligible_offers(state)
    return {"ciclo_id": cycle.id, "total": len(eligible), "ofertas": eligible}


def consultar_historico_precos(ctx: AgentContext, args: PriceHistoryArgs) -> dict[str, Any]:
    target = validate_store_scope(ctx.loja_id, args.loja_id)
    with ctx.db.transaction() as session:
        records = list_purchase_memory(
            session, loja_id=target, sku_interno=args.sku, fornecedor_cnpj=args.fornecedor_cnpj, limit=50,
        )
    return {"loja_id": target, "registros": records}


def comparar_precos(ctx: AgentContext, args: CycleQueryArgs) -> dict[str, Any]:
    with ctx.db.transaction() as session:
        target, cycle, state = _load_cycle(session, ctx, args.loja_id, args.ciclo_id)
        eligible = _eligible_offers(state)
        comparisons = []
        tol_bps = ctx.policy.tolerancia_aumento_bps
        for line in state.get("linhas", []):
            if not line.get("quantidade"):
                continue
            sku_offers = [o for o in eligible if o["sku"] == line["sku"]]
            sku_offers.sort(key=lambda o: Decimal(o["preco"]))
            ref_price = Decimal(str(line["custo_referencia"])) if line.get("custo_referencia") is not None else None
            hist = list_purchase_memory(session, loja_id=target, sku_interno=line["sku"], limit=5)
            baseline = ref_price or (Decimal(hist[0]["valor_unitario_centavos"]) / 100 if hist and hist[0].get("valor_unitario_centavos") else None)
            alerts = []
            for o in sku_offers:
                p = Decimal(o["preco"])
                if baseline and baseline > 0:
                    delta_bps = int(((p - baseline) / baseline) * 10_000)
                    if delta_bps > tol_bps:
                        alerts.append({"cnpj": o["cnpj"], "aumento_bps": delta_bps, "preco": o["preco"], "referencia": str(baseline)})
                        ctx.add_pendency("preco_elevado", f"SKU {line['sku']} com aumento de {delta_bps / 100:.1f}% em {o['cnpj']}.", sku=line["sku"], cnpj=o["cnpj"])
            comparisons.append({
                "sku": line["sku"],
                "melhor_preco": sku_offers[0]["preco"] if sku_offers else None,
                "ofertas": [{"cnpj": o["cnpj"], "preco": o["preco"], "saldo": o["saldo"], "prazo_dias": o.get("prazo_dias")} for o in sku_offers],
                "alertas_aumento": alerts,
            })
    return {"ciclo_id": cycle.id, "comparacoes": comparisons}


def calcular_custo_total(ctx: AgentContext, args: TotalCostArgs) -> dict[str, Any]:
    validate_store_scope(ctx.loja_id, args.loja_id)
    gross = sum(int(i["volumes"]) * int(i["preco_centavos"]) for i in args.itens)
    delivery = Delivery(
        id=args.fornecedor,
        fornecedor=args.fornecedor,
        frete_centavos=args.frete_centavos,
        outros_custos_centavos=args.outros_custos_centavos,
        minimo_centavos=args.minimo_centavos,
        desconto_a_partir_centavos=args.desconto_a_partir_centavos,
        desconto_centavos=args.desconto_centavos,
    )
    bill = invoice(delivery, gross)
    bill["atingiu_minimo"] = gross >= args.minimo_centavos
    return bill


def consultar_condicoes_comerciais(ctx: AgentContext, args: CycleQueryArgs) -> dict[str, Any]:
    with ctx.db.transaction() as session:
        _, cycle, state = _load_cycle(session, ctx, args.loja_id, args.ciclo_id)
    by_supplier: dict[str, dict[str, Any]] = {}
    for offer in _eligible_offers(state):
        cnpj = offer["cnpj"]
        by_supplier.setdefault(cnpj, {
            "cnpj": cnpj,
            "frete": offer.get("frete"),
            "outros_custos": offer.get("outros_custos"),
            "minimo_pedido": offer.get("minimo_pedido", "0.00"),
            "prazo_dias": offer.get("prazo_dias"),
            "pagamento": offer.get("pagamento"),
            "validade": offer.get("validade"),
        })
    return {"ciclo_id": cycle.id, "condicoes": list(by_supplier.values())}


def simular_cenarios(ctx: AgentContext, args: SimulateScenariosArgs) -> dict[str, Any]:
    with ctx.db.transaction() as session:
        _, cycle, state = _load_cycle(session, ctx, args.loja_id, args.ciclo_id)
    excluded = set(args.excluir_fornecedores)
    eligible = _eligible_offers(state, excluded)
    demands = [
        Line(
            id=row["sku"], sku=row["sku"], quantidade=int(row["quantidade"]),
            prioridade=int(row.get("prioridade", 3)),
            prazo_maximo_dias=row.get("prazo_maximo_dias"),
            marca_obrigatoria=row.get("marca_obrigatoria"),
            permitir_divisao=row.get("permitir_divisao", True),
        )
        for row in state.get("linhas", []) if int(row.get("quantidade", 0)) > 0
    ]
    if not demands or not eligible:
        return {"ciclo_id": cycle.id, "cenarios": [], "bloqueios": ["Sem demanda positiva ou ofertas elegíveis para simulação."]}

    groups, offers_map = {}, {}
    for row in eligible:
        supplier = row["cnpj"]
        delivery = Delivery(
            id=supplier, fornecedor=supplier,
            frete_centavos=cents(row.get("frete")),
            outros_custos_centavos=cents(row.get("outros_custos")),
            minimo_centavos=cents(row.get("minimo_pedido", 0)),
        )
        if groups.setdefault(supplier, delivery) != delivery:
            raise ValueError("Condições de entrega divergentes para o mesmo fornecedor.")
        key = f"{supplier}/{row['sku']}"
        if key in offers_map:
            raise ValueError("Oferta repetida para o mesmo fornecedor e SKU.")
        offers_map[key] = Offer(
            id=key, sku=row["sku"], entrega_id=supplier,
            preco_centavos=cents(row["preco"]), saldo_volumes=int(row["saldo"]),
            embalagem=int(row["embalagem"]),
            minimo_volumes=int(row.get("minimo_volumes", 1)),
            multiplo=int(row.get("multiplo", 1)),
            prazo_dias=int(row["prazo_dias"]) if row.get("prazo_dias") is not None else None,
            validade=row.get("validade"), marca=row.get("marca"),
        )
    budget_cents, partial = _commercial_bounds(ctx, cycle, args)
    scenario = Scenario(
        data_referencia=datetime.now(ZoneInfo("America/Bahia")).date(),
        linhas=demands, ofertas=list(offers_map.values()), entregas=list(groups.values()),
        orcamento_centavos=budget_cents if partial else None,
        tolerancia_bps=args.tolerancia_bps if args.tolerancia_bps is not None else ctx.policy.tolerancia_aumento_bps,
    )
    result = simulate(scenario)
    ctx.add_evidence("simulacao_cenarios", f"Simulados {len(result['cenarios'])} cenários ({result['algoritmo']}).")
    return {"ciclo_id": cycle.id, **result}


def validar_orcamento(ctx: AgentContext, args: SimulateScenariosArgs) -> dict[str, Any]:
    with ctx.db.transaction() as session:
        _, cycle, state = _load_cycle(session, ctx, args.loja_id, args.ciclo_id)
    eligible = _eligible_offers(state, set(args.excluir_fornecedores))
    budget_cents, partial = _commercial_bounds(ctx, cycle, args)
    budget = reais(budget_cents) if budget_cents is not None else None
    plan = allocate(state.get("linhas", []), eligible, budget, permitir_compra_parcial=partial)
    guardrail_blocks = validate_proposal_guardrails(offers=eligible, scenario_result=plan, policy=ctx.policy)
    if guardrail_blocks:
        plan["bloqueios"] = [*plan.get("bloqueios", []), *guardrail_blocks]
    return {"ciclo_id": cycle.id, **plan}


def verificar_pedidos_minimos(ctx: AgentContext, args: CycleQueryArgs) -> dict[str, Any]:
    with ctx.db.transaction() as session:
        _, cycle, state = _load_cycle(session, ctx, args.loja_id, args.ciclo_id)
    eligible = _eligible_offers(state)
    max_possible: dict[str, int] = {}
    min_required: dict[str, int] = {}
    demand_by_sku = {row["sku"]: int(row["quantidade"]) for row in state.get("linhas", []) if row.get("quantidade")}
    for offer in eligible:
        cnpj = offer["cnpj"]
        demand = demand_by_sku.get(offer["sku"], 0)
        volumes = min(demand // int(offer["embalagem"]), int(offer["saldo"]))
        multiple = int(offer.get("multiplo", 1))
        volumes -= volumes % multiple
        if volumes >= int(offer.get("minimo_volumes", 1)):
            max_possible[cnpj] = max_possible.get(cnpj, 0) + volumes * cents(offer["preco"])
        min_required[cnpj] = max(min_required.get(cnpj, 0), cents(offer.get("minimo_pedido", 0)) or 0)
    issues = []
    for cnpj, min_c in min_required.items():
        if max_possible.get(cnpj, 0) < min_c:
            issues.append({
                "cnpj": cnpj,
                "minimo_centavos": min_c,
                "maximo_atingivel_centavos": max_possible.get(cnpj, 0),
                "faltante_centavos": min_c - max_possible.get(cnpj, 0),
            })
            ctx.add_pendency("abaixo_minimo", f"Fornecedor {cnpj} não atinge pedido mínimo.", cnpj=cnpj)
    return {"ciclo_id": cycle.id, "fornecedores_abaixo_minimo": issues}


def redistribuir_compra(ctx: AgentContext, args: SimulateScenariosArgs) -> dict[str, Any]:
    return validar_orcamento(ctx, args)


def identificar_oportunidades_negociacao(ctx: AgentContext, args: CycleQueryArgs) -> dict[str, Any]:
    comp = comparar_precos(ctx, args)
    opportunities = []
    for row in comp["comparacoes"]:
        if len(row["ofertas"]) == 1:
            opportunities.append({
                "sku": row["sku"],
                "tipo": "oferta_unica",
                "cnpj": row["ofertas"][0]["cnpj"],
                "motivo": "Apenas um fornecedor elegível; buscar segundo fornecedor ou negociar desconto.",
            })
        for alert in row["alertas_aumento"]:
            opportunities.append({
                "sku": row["sku"],
                "tipo": "aumento_preco",
                "cnpj": alert["cnpj"],
                "motivo": f"Preço {alert['preco']} acima da referência {alert['referencia']}.",
            })
    return {"ciclo_id": comp["ciclo_id"], "oportunidades": opportunities}


def preparar_negociacao(ctx: AgentContext, args: NegotiationArgs) -> dict[str, Any]:
    validate_store_scope(ctx.loja_id, args.loja_id)
    draft = (
        f"Olá, estamos cotando {args.quantidade} unidade(s) de {args.descricao} (SKU {args.sku}). "
        f"{args.motivo}. Conseguem melhorar o valor total com frete e confirmar saldo, validade e prazo?"
    )
    return {
        "fornecedor_cnpj": args.fornecedor_cnpj,
        "sku": args.sku,
        "rascunho_editavel": draft,
        "enviado": False,
        "aviso": "Mensagem apenas para revisão e cópia pelo comprador. Não cita concorrentes nem promessas futuras.",
    }


def preparar_proposta(ctx: AgentContext, args: ProposalArgs) -> dict[str, Any]:
    with ctx.db.transaction(write=True) as session:
        target, cycle, state = _load_cycle(session, ctx, args.loja_id, args.ciclo_id)
        if not cycle.rodada_id:
            return {"ciclo_id": cycle.id, "pronta": False, "motivo": "Rodada de cotação ainda não aberta no ciclo."}
        budget, partial = _commercial_bounds(ctx, cycle)
        candidate = wf_proposals.scenario(cycle, state)
        total = cents(candidate.get("total"))
        waiting = set(state.get("fornecedores_cnpj", [])) - {item["cnpj"] for item in state.get("fontes", [])}
        reasons = validate_proposal_guardrails(
            offers=_eligible_offers(state), scenario_result=candidate, policy=ctx.policy,
        )
        if budget is not None and (total is None or total > budget):
            reasons.append("O cenário do ciclo precisa ser revisado para respeitar o teto autorizado.")
        if cycle.leitura.get("permitir_compra_parcial") and not partial and candidate.get("faltas"):
            reasons.append("A execução não autoriza a política de atendimento parcial do ciclo.")
        if waiting and not state.get("encerrada"):
            reasons.append("A rodada ainda aguarda respostas. O comprador pode encerrá-la com uma justificativa.")
        if reasons:
            for reason in reasons:
                ctx.add_pendency("proposta_bloqueada", reason, ciclo_id=cycle.id)
            return {"ciclo_id": cycle.id, "pronta": False, "bloqueios": reasons, "proposta_id": None}
        request = session.get(flow.Replenishment, cycle.reposicao_id)
        if request and request.status in {operation.APROVADA, operation.CONFIRMADA, operation.ENTREGUE}:
            return {"ciclo_id": cycle.id, "pronta": False, "motivo": "A reposição já passou pela aprovação humana.",
                    "proposta_id": None}
        cmd = flow.Calculate(
            versao_esperada=cycle.versao,
            versao_reposicao=request.versao if request else None,
            autor=ctx.autor,
            motivo=args.motivo or "Cenário preparado pelo Agente Comprador",
        )
        wf_proposals.calculate(session, cycle, cmd)
        updated = flow.view(session, cycle)
        cenario = updated.get("cenario") or {}
        if cenario.get("pedidos") and not cenario.get("bloqueios") and not updated.get("proposta_id"):
            propose_cmd = flow.Command(
                versao_esperada=updated["versao"],
                versao_reposicao=updated["versao_reposicao"],
                autor=ctx.autor,
            )
            wf_proposals.propose(session, cycle, propose_cmd)
            updated = flow.view(session, cycle)
            for order in cenario.get("pedidos", []):
                for item in order.get("itens", []):
                    record_purchase_memory(
                        session,
                        loja_id=target,
                        ciclo_id=cycle.id,
                        sku_interno=item["sku"],
                        fornecedor_cnpj=order["cnpj"],
                        tipo_registro="cenario",
                        quantidade=item["quantidade"],
                        valor_unitario_centavos=cents(item["preco"]),
                        valor_total_centavos=cents(item["subtotal"]),
                        unidade=item.get("unidade"),
                        origem="preparar_proposta",
                    )
    return {
        "ciclo_id": updated["id"],
        "proposta_id": updated.get("proposta_id"),
        "aprovada": False,
        "cenario": updated.get("cenario"),
        "aguardando_aprovacao_humana": True,
    }


def gerar_rascunho_pedido(ctx: AgentContext, args: CycleQueryArgs) -> dict[str, Any]:
    val = validar_orcamento(ctx, SimulateScenariosArgs(loja_id=args.loja_id, ciclo_id=args.ciclo_id))
    drafts = []
    for order in val.get("pedidos", []):
        drafts.append({
            "fornecedor_cnpj": order["cnpj"],
            "subtotal": order["subtotal"],
            "frete": order["frete"],
            "outros_custos": order["outros_custos"],
            "itens": order["itens"],
            "status": "rascunho_aguardando_aprovacao",
        })
    return {
        "ciclo_id": val["ciclo_id"],
        "rascunhos_pedido": drafts,
        "faltas": val.get("faltas", []),
        "bloqueios": val.get("bloqueios", []),
        "total": val.get("total"),
        "conhecido": val.get("conhecido"),
    }


PURCHASING_TOOLS = [
    AgentTool("consultar_ofertas_elegiveis", "Lista ofertas elegíveis do ciclo após filtros e recusas.", CycleQueryArgs, consultar_ofertas_elegiveis, ("coordenador", "comprador")),
    AgentTool("consultar_historico_precos", "Consulta histórico de preços cotados, aprovados e comprados na loja.", PriceHistoryArgs, consultar_historico_precos, ("comprador",)),
    AgentTool("comparar_precos", "Compara preços normalizados e sinaliza aumentos acima da tolerância da política.", CycleQueryArgs, comparar_precos, ("comprador",)),
    AgentTool("calcular_custo_total", "Calcula custo completo de uma remessa (mercadoria, frete, descontos, mínimo).", TotalCostArgs, calcular_custo_total, ("comprador",)),
    AgentTool("consultar_condicoes_comerciais", "Lista frete, mínimos, prazos e validade das ofertas elegíveis.", CycleQueryArgs, consultar_condicoes_comerciais, ("comprador",)),
    AgentTool("simular_cenarios", "Executa simulação multi-objetivo (menor custo, equilibrado, mais rápido).", SimulateScenariosArgs, simular_cenarios, ("coordenador", "comprador")),
    AgentTool("validar_orcamento", "Executa validação financeira independente e política de orçamento.", SimulateScenariosArgs, validar_orcamento, ("comprador",)),
    AgentTool("verificar_pedidos_minimos", "Verifica fornecedores que podem não atingir o pedido mínimo.", CycleQueryArgs, verificar_pedidos_minimos, ("comprador",)),
    AgentTool("redistribuir_compra", "Redistribui a compra excluindo fornecedores inviáveis ou ajustando ao orçamento.", SimulateScenariosArgs, redistribuir_compra, ("comprador",)),
    AgentTool("identificar_oportunidades_negociacao", "Detecta itens com aumento de preço ou oferta única para negociação.", CycleQueryArgs, identificar_oportunidades_negociacao, ("comprador",)),
    AgentTool("preparar_negociacao", "Prepara rascunho editável de negociação sem envio externo.", NegotiationArgs, preparar_negociacao, ("comprador",)),
    AgentTool("preparar_proposta", "Consolida proposta do ciclo aguardando aprovação humana explícita.", ProposalArgs, preparar_proposta, ("comprador",)),
    AgentTool("gerar_rascunho_pedido", "Gera rascunhos de pedido por fornecedor sem emissão no ERP.", CycleQueryArgs, gerar_rascunho_pedido, ("comprador",)),
]
