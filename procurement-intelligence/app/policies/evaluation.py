"""Interpretação, precedência, comparação e simulação de impacto de políticas."""
import re
from copy import deepcopy
from decimal import Decimal
from typing import Any

from app.planning.demand import Policy as DemandPolicy, coverage
from .schema import StoreId, StorePolicySchema

SAMPLE_SNAPSHOT = {
    "sku": "EX-0001",
    "unidade": "UN",
    "data_corte": "2026-12-13",
    "saldo": 14,
    "reservas": 2,
    "entradas": [{"id": "pedido-sim", "dia": 4, "pendente": 10, "confirmada": True}],
    "janelas": [
        {"dias": 30, "vendas": 60, "devolucoes": 0, "dias_observados": 30},
        {"dias": 60, "vendas": 110, "devolucoes": 2, "dias_observados": 60},
        {"dias": 90, "vendas": 150, "devolucoes": 3, "dias_observados": 90},
    ],
}

INHERITABLE_FIELDS = (
    "cobertura_desejada_dias",
    "estoque_seguranca_dias",
    "janela_vendas_dias",
    "prazo_padrao_dias",
    "tolerancia_aumento_bps",
    "meta_fornecedores_por_item",
    "permitir_compra_parcial",
    "limite_excesso_embalagem_pct",
    "revisar_excesso_embalagem",
)


def resolve_effective_params(
    policy: StorePolicySchema, *, sku: str | None = None, categoria: str | None = None,
) -> dict[str, Any]:
    """Precedência: regra de SKU > categoria > loja > padrão explícito."""
    base = policy.model_dump()
    effective = {field: base[field] for field in INHERITABLE_FIELDS}
    origins = {field: "loja" for field in INHERITABLE_FIELDS}

    if categoria and categoria in policy.regras_categoria:
        for key, value in policy.regras_categoria[categoria].items():
            if key in effective:
                effective[key] = value
                origins[key] = f"categoria:{categoria}"

    if sku and sku in policy.regras_sku:
        for key, value in policy.regras_sku[sku].items():
            if key in effective:
                effective[key] = value
                origins[key] = f"sku:{sku}"

    return {"parametros": effective, "origens": origins}


def compare_policies(before: StorePolicySchema, after: StorePolicySchema) -> list[dict[str, Any]]:
    """Lista diferenças entre duas políticas estruturadas."""
    left = before.model_dump()
    right = after.model_dump()
    diffs = []
    for key in sorted(set(left) | set(right)):
        if left.get(key) != right.get(key):
            diffs.append({"campo": key, "anterior": left.get(key), "proposto": right.get(key)})
    return diffs


def simulate_policy_impact(
    before: StorePolicySchema, after: StorePolicySchema, snapshots: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Simula impacto da mudança de política sobre leituras congeladas sem publicar."""
    samples = snapshots or [deepcopy(SAMPLE_SNAPSHOT)]
    old_demand = DemandPolicy(
        janela_base_dias=before.janela_vendas_dias,
        prazo_dias=before.prazo_padrao_dias,
        cobertura_dias=before.cobertura_desejada_dias,
        seguranca_dias=before.estoque_seguranca_dias,
    )
    new_demand = DemandPolicy(
        janela_base_dias=after.janela_vendas_dias,
        prazo_dias=after.prazo_padrao_dias,
        cobertura_dias=after.cobertura_desejada_dias,
        seguranca_dias=after.estoque_seguranca_dias,
    )
    items = []
    for snap in samples:
        res_before = coverage(snap, old_demand)
        res_after = coverage(snap, new_demand)
        q_before = res_before["necessidade"]
        q_after = res_after["necessidade"]
        items.append({
            "sku": res_after["sku"],
            "necessidade_anterior": q_before,
            "necessidade_proposta": q_after,
            "diferenca_unidades": (q_after - q_before) if q_before is not None and q_after is not None else None,
            "novas_pendencias": sorted(set(res_after["pendencias"]) - set(res_before["pendencias"])),
        })
    return {
        "diferencas_parametros": compare_policies(before, after),
        "impacto_itens": items,
        "orcamento_anterior_centavos": before.orcamento_centavos,
        "orcamento_proposto_centavos": after.orcamento_centavos,
        "usou_amostra_padrao": snapshots is None,
    }


def _extract_money_cents(text: str) -> int | None:
    match = re.search(r"(?:r\$\s*)?(\d+(?:[.,]\d+)?)\s*(mil)?", text, flags=re.IGNORECASE)
    if not match:
        return None
    raw = Decimal(match.group(1).replace(",", "."))
    if match.group(2):
        raw *= 1000
    return int((raw * 100).to_integral_value())


def parse_policy_instruction(
    store_id: StoreId, instruction: str, base_policy: StorePolicySchema | None = None,
) -> tuple[StorePolicySchema, list[str], list[str]]:
    """Converte instrução em linguagem natural em StorePolicySchema validado com ambiguidades."""
    base = (base_policy or StorePolicySchema(loja_id=store_id)).model_dump()
    base["loja_id"] = store_id
    lowered = instruction.casefold()
    interpretations: list[str] = []
    ambiguities: list[str] = []

    if m := re.search(r"cobertura\s+(?:de\s+)?(\d{1,3})\s+dias?", lowered):
        days = int(m.group(1))
        base["cobertura_desejada_dias"] = days
        interpretations.append(f"cobertura_desejada_dias = {days}")
        if "prazo" not in lowered:
            ambiguities.append("Confirmar se a cobertura de dias inclui ou não o prazo de entrega do fornecedor.")

    if m := re.search(r"seguran[çc]a\s+(?:de\s+)?(\d{1,3})\s+dias?", lowered):
        sec = int(m.group(1))
        base["estoque_seguranca_dias"] = sec
        interpretations.append(f"estoque_seguranca_dias = {sec}")

    if m := re.search(r"janela\s+(?:de\s+)?(30|60|90)\s+dias?", lowered):
        win = int(m.group(1))
        base["janela_vendas_dias"] = win
        interpretations.append(f"janela_vendas_dias = {win}")

    if m := re.search(r"prazo\s+(?:padr[ãa]o\s+)?(?:de\s+)?(\d{1,3})\s+dias?", lowered):
        lead = int(m.group(1))
        base["prazo_padrao_dias"] = lead
        interpretations.append(f"prazo_padrao_dias = {lead}")

    if m := re.search(r"(?:aument\w*|varia[çc][ãa]o|alta)[^0-9]{0,25}(\d+(?:[.,]\d+)?)\s*%", lowered):
        pct = Decimal(m.group(1).replace(",", "."))
        bps = int((pct * 100).to_integral_value())
        base["tolerancia_aumento_bps"] = bps
        interpretations.append(f"tolerancia_aumento_bps = {bps} ({pct}%)")

    if m := re.search(r"(?:or[çc]amento|teto|limite)[^0-9r$]{0,20}((?:r\$\s*)?\d+(?:[.,]\d+)?\s*(?:mil)?)", lowered):
        cents = _extract_money_cents(m.group(1))
        if cents is not None:
            base["orcamento_centavos"] = cents
            interpretations.append(f"orcamento_centavos = {cents}")

    if m := re.search(r"(\d{1,2})\s+fornecedores?", lowered):
        count = max(1, min(10, int(m.group(1))))
        base["meta_fornecedores_por_item"] = count
        interpretations.append(f"meta_fornecedores_por_item = {count}")

    if "compra parcial" in lowered or "atendimento parcial" in lowered:
        allow = not any(neg in lowered for neg in ("não permitir compra parcial", "sem compra parcial", "proibir compra parcial"))
        base["permitir_compra_parcial"] = allow
        interpretations.append(f"permitir_compra_parcial = {allow}")

    if "ruptura" in lowered and ("prioriz" in lowered or "primeiro" in lowered):
        base["prioridades_reposicao"] = ["ruptura", "abaixo_seguranca", "reposicao_normal", "oportunidade"]
        interpretations.append("prioridades_reposicao prioriza ruptura")

    if not interpretations:
        ambiguities.append("Não foi possível mapear parâmetros numéricos na instrução; revise os valores manualmente.")

    return StorePolicySchema.model_validate(base), interpretations, ambiguities
