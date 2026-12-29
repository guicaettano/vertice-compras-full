"""Simulação em uma leitura congelada. Não acessa nem altera o ERP."""
from collections import defaultdict
from datetime import date, timedelta
from decimal import Decimal, ROUND_CEILING
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, model_validator


class Input(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)


Label = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=160)]
Amount = Annotated[int, Field(strict=True, ge=0, le=10**9)]
Days = Annotated[int, Field(strict=True, ge=0, le=365)]


class Policy(Input):
    janela_base_dias: Literal[30, 60, 90, 180, 365] = 30
    prazo_dias: Days
    cobertura_dias: Days
    seguranca_dias: Days
    minimo_dias_observados: Days = 1

    @model_validator(mode="after")
    def check_days(self):
        if not 1 <= self.minimo_dias_observados <= self.janela_base_dias:
            raise ValueError("Mínimo de observação deve estar dentro da janela.")
        if self.prazo_dias + self.cobertura_dias == 0:
            raise ValueError("Informe um horizonte de pelo menos um dia.")
        return self


class Window(Input):
    """Totais da fonte já filtrados pelos dias observáveis e sem cancelamentos."""
    dias: Literal[30, 60, 90, 180, 365]
    vendas: Amount | None = None
    devolucoes: Amount | None = None
    dias_observados: Days | None = None
    completa: bool = True
    unidade: Label | None = None

    @model_validator(mode="after")
    def check_observed(self):
        if self.dias_observados is not None and self.dias_observados > self.dias:
            raise ValueError("Os dias observados excedem a janela.")
        return self


class Arrival(Input):
    id: Label
    dia: int | None = Field(default=None, strict=True, ge=1, le=3650)
    pendente: Amount
    confirmada: bool = Field(strict=True)


class Snapshot(Input):
    sku: Label
    unidade: Label
    data_corte: date = Field(ge=date(1901, 1, 1), le=date(9996, 12, 31))
    saldo: int = Field(strict=True, ge=-(10**9), le=10**9)
    tipo_saldo: Literal["fisico", "disponivel"] = "fisico"
    reservas: Amount | None = None
    entradas: list[Arrival] | None = Field(default=None, max_length=1000)
    janelas: list[Window] = Field(max_length=3)

    @model_validator(mode="after")
    def check_uniqueness(self):
        if len({w.dias for w in self.janelas}) != len(self.janelas):
            raise ValueError("Janela repetida.")
        if self.entradas and len({e.id for e in self.entradas}) != len(self.entradas):
            raise ValueError("Entrada repetida. Confira a identificação de origem.")
        return self


class Simulation(Input):
    politica: Policy
    leitura: Snapshot
    comparar_com: Policy | None = None


def line_from_coverage(line: dict) -> dict:
    """Conferir o vínculo entre simulação, produto e leitura antes de congelar."""
    request = Simulation.model_validate(line["simulacao"])
    result = coverage(request.leitura, request.politica)
    if result["estado"] != "calculada" or result["disponivel"] < 0:
        raise ValueError("Corrija as pendências da cobertura e confirme o saldo disponível.")
    if any(line.get(field, 0) != result[metric] for field, metric in (
        ("sku", "sku"), ("unidade", "unidade"), ("saldo", "disponivel"),
        ("alvo", "alvo"), ("entrada_elegivel", "entrada_elegivel"),
    )):
        raise ValueError("A linha diverge da leitura de cobertura. Refaça a simulação.")
    if line.get("quantidade") not in (None, result["necessidade"]):
        raise ValueError("Ajuste a quantidade de cobertura com justificativa após criar o ciclo.")
    # A projeção completa é reprodutível. Evite guardar centenas de dias por revisão.
    summary = {k: v for k, v in result.items() if k not in {"projecao", "janelas", "politica"}}
    return {
        **line, "origem": "cobertura", "resultado_cobertura": summary,
        "quantidade_sugerida": result["necessidade"], "quantidade": result["necessidade"],
    }


def coverage(leitura: Snapshot | dict, politica: Policy | dict) -> dict:
    source, policy = Snapshot.model_validate(leitura), Policy.model_validate(politica)
    horizon = policy.prazo_dias + policy.cobertura_dias
    pending, warnings = [], []
    result = {
        "sku": source.sku, "unidade": source.unidade, "versao_algoritmo": "cobertura-v1",
        "politica": policy.model_dump(), "horizonte": horizon,
        "inicio": (source.data_corte - timedelta(days=policy.janela_base_dias)).isoformat(),
        "fim_exclusivo": source.data_corte.isoformat(), "fuso": "America/Bahia",
        "janelas": [w.model_dump() for w in source.janelas],
        "avisos": warnings, "pendencias": pending, "estado": "bloqueada",
        "taxa": None, "disponivel": None, "cobertura_atual": None, "risco": None,
        "alvo": None, "entrada_elegivel": None, "necessidade": None, "projecao": [],
    }
    window = next((w for w in source.janelas if w.dias == policy.janela_base_dias), None)
    if source.saldo < 0:
        pending.append("Confira o significado do saldo negativo na origem.")
    if not window or not window.completa or window.vendas is None or window.devolucoes is None:
        pending.append("Janela incompleta. Confirme vendas e devoluções vinculadas.")
        return result
    if window.unidade and window.unidade != source.unidade:
        pending.append("Unidade das vendas diferente da unidade do estoque.")
    net = window.vendas - window.devolucoes
    if net < 0:
        pending.append("Vendas líquidas negativas.")
    observed = window.dias_observados
    if observed is None:
        warnings.append("Sem histórico de disponibilidade. Foi usada a janela completa.")
        observed = window.dias
        if net == 0:
            pending.append("Sem vendas e sem dados de disponibilidade para confirmar o giro.")
    if observed < policy.minimo_dias_observados:
        pending.append("Poucos dias de disponibilidade observados.")
    if source.tipo_saldo == "fisico" and source.reservas is None:
        pending.append("Confirme as reservas ainda não descontadas.")
    if policy.janela_base_dias == 180:
        # Totais acumulados. Calcule cada faixa separadamente, sem contar vendas duas vezes.
        periods = {w.dias: w for w in source.janelas}
        if set(periods) != {30, 90, 180} or any(
            not w.completa or w.dias_observados != w.dias or w.vendas is None
            or w.devolucoes is None or w.unidade != source.unidade for w in periods.values()
        ):
            pending.append("Confirme as janelas completas de 30, 90 e 180 dias na mesma unidade.")
        else:
            recent, quarter, semester = (periods[d].vendas - periods[d].devolucoes for d in (30, 90, 180))
            if not 0 <= recent <= quarter <= semester:
                pending.append("Vendas líquidas inconsistentes entre janelas.")
            else:
                # Denominador comum para 40% / 30, 35% / 60 e 25% / 90.
                net = 48 * recent + 21 * (quarter - recent) + 10 * (semester - quarter)
                observed = 3600
                result["versao_algoritmo"] = "cobertura-ponderada-v1"
    if pending:
        return result
    available = source.saldo - (source.reservas if source.tipo_saldo == "fisico" else 0)
    deliveries = defaultdict(int)
    if source.entradas is None:
        pending.append("Confira os pedidos em trânsito antes de concluir.")
    for entry in source.entradas or []:
        if not entry.pendente:
            continue
        if not entry.confirmada or entry.dia is None:
            pending.append(f"Confirme a entrada {entry.id} e seu prazo.")
        elif entry.dia > horizon:
            warnings.append(f"Entrada {entry.id} após o horizonte. Avalie o excesso futuro.")
        else:
            deliveries[entry.dia] += entry.pendente
    incoming = sum(deliveries.values())
    # Multiplicar antes de dividir evita que 1/30 arredondado altere o teto.
    target = int((Decimal(net * (horizon + policy.seguranca_dias)) / observed)
                 .to_integral_value(rounding=ROUND_CEILING))
    result.update(
        estado="provisoria" if pending else "calculada",
        taxa=float(Decimal(net) / observed), dias_observados=180 if policy.janela_base_dias == 180 else observed,
        disponivel=available,
        cobertura_atual=float(Decimal(available * observed) / net) if net else None,
        alvo=target, entrada_elegivel=incoming, necessidade=max(0, target - available - incoming),
    )
    # Dia 1 começa no corte local. Recebimento no início, consumo ao longo do dia.
    balance = available
    for day in range(1, horizon + 1):
        balance += deliveries[day]
        projected = Decimal(balance * observed - net * day) / observed
        when = (source.data_corte + timedelta(days=day - 1)).isoformat()
        result["projecao"].append({
            "dia": day, "data": when, "entrada": deliveries[day], "saldo": float(projected),
        })
        if projected < 0 and day < policy.prazo_dias and not result["risco"]:
            result["risco"] = {"dia": day, "data": when, "quantidade": float(-projected)}
            warnings.append("Risco de ruptura antes da entrega. Avalie antecipação ou entrega parcial.")
    return result
