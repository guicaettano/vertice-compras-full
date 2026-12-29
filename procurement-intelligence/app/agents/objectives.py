"""Interpretação determinística dos parâmetros de uma compra."""
import re
import unicodedata
from decimal import Decimal
from typing import Any

from pydantic import Field, StrictBool, StrictInt, field_validator

from app.policies.schema import StoreId
from .schemas import AgentId, StrictModel

MAX_BUDGET_REAIS = Decimal("10000000000")
PT_BR_NUMBER = re.compile(r"(?:[0-9]{1,3}(?:\.[0-9]{3})+|[0-9]+)(?:,[0-9]{1,2})?")
OBJECTIVE_MONEY = re.compile(
    r"(?P<currency>r\$)\s*(?P<amount>[+-]?[0-9][0-9.,]*)?\s*(?P<scale>mil\b)?"
    r"|(?<![\w.,+-])(?P<bare>[+-]?[0-9][0-9.,]*)\s*(?P<suffix>mil\b(?:\s+reais\b)?|reais\b)"
)
STORE_NAMES = {
    "rr-motos": re.compile(r"\b(?:rr-motos|r\s*&\s*r\s+motos|cci)\b"),
    "rr-autopecas": re.compile(r"\b(?:rr-autopecas|r\s*&\s*r\s+auto\s*pecas|tag\s*plus)\b"),
}


def _decimal_string(value: Decimal) -> str:
    if not value.is_finite() or value < 0 or value > MAX_BUDGET_REAIS:
        raise ValueError("O orçamento deve estar entre zero e R$ 10 bilhões.")
    if value != value.quantize(Decimal("0.01")):
        raise ValueError("O orçamento deve ter no máximo duas casas decimais.")
    return format(value, ".2f")


def parse_brazilian_money(number: str, *, thousands: bool = False) -> str:
    if len(number) > 25 or PT_BR_NUMBER.fullmatch(number) is None:
        raise ValueError("Informe um valor monetário válido no formato brasileiro.")
    value = Decimal(number.replace(".", "").replace(",", "."))
    return _decimal_string(value * 1000 if thousands else value)


class ObjectiveParameters(StrictModel):
    orcamento_reais: str | None = None
    horizonte_dias: StrictInt | None = Field(default=None, ge=1, le=365)
    janela_vendas_dias: StrictInt | None = Field(default=None, ge=1, le=365)
    estoque_seguranca_dias: StrictInt | None = Field(default=None, ge=0, le=180)
    priorizar_ruptura: StrictBool | None = None
    permitir_compra_parcial: StrictBool | None = None
    categorias: list[str] | None = Field(default=None, max_length=30)
    marcas: list[str] | None = Field(default=None, max_length=30)
    fornecedores_preferenciais: list[str] | None = Field(default=None, max_length=30)
    foco: list[AgentId] | None = Field(default=None, max_length=3)

    @field_validator("orcamento_reais", mode="before")
    @classmethod
    def normalize_budget(cls, value: Any) -> str | None:
        if value is None:
            return None
        if type(value) is int or (
            isinstance(value, str) and re.fullmatch(r"[0-9]{1,15}(?:\.[0-9]{1,2})?", value)
        ):
            return _decimal_string(Decimal(value))
        raise ValueError("Informe o orçamento como um valor decimal com ponto ou como um inteiro.")

    @field_validator("janela_vendas_dias")
    @classmethod
    def validate_sales_window(cls, value: int | None) -> int | None:
        if value is not None and value not in (30, 60, 90):
            raise ValueError("Use uma janela de vendas de 30, 60 ou 90 dias.")
        return value


def _extract_budget(text: str, issues: list[str]) -> str | None:
    values: set[str] = set()
    limits: set[str] = set()
    for match in OBJECTIVE_MONEY.finditer(text):
        number = match["amount"] or match["bare"]
        tail = text[match.end():]
        lead = re.split(r"[;!?]|\.(?=\s|$)|\bmas\b", text[:match.start()])[-1]
        if not number or re.match(r"[\d]|[.,]\d|\s*(?:milh|bilh)", tail):
            issues.append("Informe um valor monetário válido no formato brasileiro.")
            continue
        # O ponto ou a vírgula depois do valor pode encerrar a frase ou oração.
        if number[-1] in ".," and (not tail or tail[0].isspace() or re.match(r"[a-z]", tail)):
            number = number[:-1]
        thousands = bool(match["scale"] or (match["suffix"] or "").startswith("mil"))
        try:
            value = parse_brazilian_money(number, thousands=thousands)
        except ValueError as error:
            issues.append(str(error))
            continue
        reference = re.search(r"\b(?:referencia|historico|anterior|custava)\b[^.;!?]*$", lead)
        if reference:
            continue
        values.add(value)
        if re.search(r"\b(?:ate|teto(?: de)?|limite(?: de)?|gastar apenas|gastar no maximo)\s*$", lead):
            limits.add(value)
    if len(values) > 1:
        if len(limits) == 1 and Decimal(next(iter(limits))) == min(map(Decimal, values)):
            return next(iter(limits))
        issues.append("Há mais de um valor monetário. Confirme o teto desta compra.")
        return None
    return next(iter(values), None)


def parse_objective(
    objective: str,
    explicit_store: StoreId | None = None,
    explicit_params: dict[str, Any] | None = None,
    *,
    context_store: StoreId | None = None,
) -> tuple[StoreId | None, dict[str, Any], list[str]]:
    text = "".join(c for c in unicodedata.normalize("NFD", objective.casefold()) if not unicodedata.combining(c))
    issues: list[str] = []
    stores = [key for key, pattern in STORE_NAMES.items() if pattern.search(text)]
    mentioned = stores[0] if len(stores) == 1 else None
    store = explicit_store or mentioned or context_store
    if len(stores) > 1 or re.search(r"\b(?:as duas|ambas as) lojas\b", text):
        issues.append("A execução é por loja. Informe uma loja para cada análise.")
    elif store is None:
        issues.append("Informe a loja desta execução.")
    elif (mentioned and mentioned != store) or (context_store and context_store != store):
        issues.append("A loja selecionada diverge do objetivo ou do ciclo. Confirme a loja antes de continuar.")

    explicit = ObjectiveParameters.model_validate(explicit_params or {}).model_dump(exclude_none=True)
    extracted: dict[str, Any] = {}
    if budget := _extract_budget(text, issues):
        extracted["orcamento_reais"] = budget
    day_patterns = {
        "janela_vendas_dias": r"(?:vendas|giro)\s+(?:dos ultimos\s+|de\s+)?(\d+)\s+dias?",
        "estoque_seguranca_dias": r"(?:estoque de )?seguranca\s+(?:de\s+)?(\d+)\s+dias?",
        "horizonte_dias": r"(?:cobertura de\s+|proximos\s+|para\s+)(\d+)\s+dias?",
    }
    for name, pattern in day_patterns.items():
        values = {int(value) for value in re.findall(pattern, text)}
        if len(values) > 1:
            issues.append(f"Confirme o parâmetro {name}.")
        elif values:
            extracted[name] = values.pop()
    if "horizonte_dias" not in extracted and "esta semana" in text:
        extracted["horizonte_dias"] = 7
    if re.search(r"\bprioriz\w*\s+(?:produtos em\s+)?ruptura\b", text):
        extracted["priorizar_ruptura"] = True
    if partial := re.search(r"\b(?P<negative>nao\s+)?(?:permit[aeir]+|aceit[aeir]+)\s+(?:compra|atendimento) parcial\b", text):
        extracted["permitir_compra_parcial"] = not bool(partial["negative"])
    for name, label in (
        ("categorias", r"categorias?"),
        ("marcas", r"marcas?"),
        ("fornecedores_preferenciais", r"fornecedores? preferencia(?:l|is)"),
    ):
        if match := re.search(rf"\b{label}\s*:\s*([^.;!?'\n]+)", objective, re.IGNORECASE):
            extracted[name] = [item.strip() for item in match[1].split(",") if item.strip()]

    for name in explicit.keys() & extracted.keys():
        if explicit[name] != extracted[name]:
            issues.append(f"O parâmetro {name} da interface diverge do objetivo. Confirme o valor.")
    focus = [
        agent for agent, pattern in (
            ("estoque", r"\b(?:estoque|ruptura|repor|reposicao|compra|comprar)\b"),
            ("cotacao", r"\b(?:cotacao|fornecedores?|ofertas?)\b"),
            ("comprador", r"\b(?:compar\w*|orcamento|pedidos?|compra|aprova\w*)\b"),
        ) if re.search(pattern, text)
    ]
    params = ObjectiveParameters.model_validate({
        **extracted, "foco": focus or ["estoque", "cotacao", "comprador"], **explicit,
    }).model_dump(exclude_none=True)
    return store, params, list(dict.fromkeys(issues))
