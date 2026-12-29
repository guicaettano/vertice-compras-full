"""Busca limitada sobre ofertas já classificadas. Valores internos em centavos."""
from collections import Counter, defaultdict
from datetime import date
from decimal import Decimal
from typing import Annotated

from pydantic import Field, model_validator

from .demand import Input, Label

Positive = Annotated[int, Field(strict=True, gt=0, lt=10**12)]
Amount = Annotated[int, Field(strict=True, ge=0, lt=10**12)]
Money = Annotated[int, Field(strict=True, ge=0, lt=10**14)]


class Line(Input):
    id: Label
    sku: Label
    quantidade: Positive
    prioridade: int = Field(default=3, ge=1, le=5, strict=True)
    prazo_maximo_dias: Amount | None = None
    marca_obrigatoria: Label | None = None
    permitir_divisao: bool = Field(default=True, strict=True)
    excesso_autorizado: Amount = 0


class Offer(Input):
    id: Label
    sku: Label
    entrega_id: Label
    preco_centavos: Positive
    saldo_volumes: Amount
    embalagem: Positive
    minimo_volumes: Positive = 1
    multiplo: Positive = 1
    marca: Label | None = None
    prazo_dias: Amount | None = None
    validade: date | None = None


class Delivery(Input):
    id: Label
    fornecedor: Label
    frete_centavos: Amount | None
    outros_custos_centavos: Amount | None
    minimo_centavos: Amount = 0
    frete_gratis_a_partir_centavos: Amount | None = None
    desconto_a_partir_centavos: Amount | None = None
    desconto_centavos: Amount = 0

    @model_validator(mode="after")
    def discount(self):
        if self.desconto_centavos > (self.desconto_a_partir_centavos or 0):
            raise ValueError("Desconto precisa de uma faixa compatível.")
        return self


class Scenario(Input):
    data_referencia: date
    linhas: list[Line] = Field(min_length=1, max_length=20_000)
    ofertas: list[Offer] = Field(max_length=10_000)
    entregas: list[Delivery] = Field(max_length=1000)
    orcamento_centavos: Money | None = None
    tolerancia_bps: int = Field(default=0, ge=0, le=10000, strict=True)

    @model_validator(mode="after")
    def unique(self):
        for group in (self.linhas, self.ofertas, self.entregas):
            if len({item.id for item in group}) != len(group):
                raise ValueError("Identificador duplicado no cenário.")
        ids = {item.id for item in self.entregas}
        if any(offer.entrega_id not in ids for offer in self.ofertas):
            raise ValueError("Remessa da oferta não encontrada.")
        by_sku = Counter(o.sku for o in self.ofertas)
        if sum(by_sku[line.sku] for line in self.linhas) > 20_000:
            raise ValueError("Divida a simulação em até 20 mil combinações de linhas e ofertas.")
        return self


def rejection(line, offer, day):
    if offer.sku != line.sku:
        return "SKU divergente"
    if offer.validade and offer.validade < day:
        return "oferta vencida"
    if line.marca_obrigatoria and offer.marca != line.marca_obrigatoria:
        return "marca obrigatória"
    if line.prazo_maximo_dias is not None and (
        offer.prazo_dias is None or offer.prazo_dias > line.prazo_maximo_dias
    ):
        return "prazo desconhecido ou acima do limite"
    if not offer.saldo_volumes:
        return "sem saldo"
    return None


def invoice(delivery, gross):
    """Mínimo, desconto fixo e isenção avaliados sobre a mercadoria bruta."""
    discount = delivery.desconto_centavos if (
        delivery.desconto_a_partir_centavos is not None and gross >= delivery.desconto_a_partir_centavos
    ) else 0
    freight = delivery.frete_centavos
    if delivery.frete_gratis_a_partir_centavos is not None and gross >= delivery.frete_gratis_a_partir_centavos:
        freight = 0
    other = delivery.outros_custos_centavos
    return {
        "entrega_id": delivery.id, "fornecedor": delivery.fornecedor, "mercadoria_centavos": gross,
        "desconto_centavos": discount, "frete_centavos": freight, "outros_custos_centavos": other,
        "conhecido_centavos": gross - discount + (freight or 0) + (other or 0),
        "completo": freight is not None and other is not None,
    }


def validate_plan(source: Scenario, allocations: list[dict]) -> dict:
    """Reconstituir a partir das quantidades e fontes, sem usar totais da busca."""
    lines = {line.id: line for line in source.linhas}
    offers = {offer.id: offer for offer in source.ofertas}
    by_sku = defaultdict(list)
    for offer in source.ofertas:
        by_sku[offer.sku].append(offer)
    groups = {delivery.id: delivery for delivery in source.entregas}
    stock, served, gross, splits = Counter(), Counter(), Counter(), Counter()
    items, seen = [], set()
    for item in allocations:
        line = lines.get(item.get("linha_id"))
        offer = offers.get(item.get("oferta_id"))
        count = item.get("volumes")
        if not line or not offer or rejection(line, offer, source.data_referencia):
            raise ValueError("Linha ou oferta inelegível.")
        if (line.id, offer.id) in seen:
            raise ValueError("Alocação repetida.")
        seen.add((line.id, offer.id))
        if type(count) is not int or count < offer.minimo_volumes or count % offer.multiplo:
            raise ValueError("Volume inválido para o lote.")
        stock[offer.id] += count
        if stock[offer.id] > offer.saldo_volumes:
            raise ValueError("Saldo excedido.")
        units = count * offer.embalagem
        served[line.id] += units
        splits[line.id] += 1
        if served[line.id] > line.quantidade + line.excesso_autorizado:
            raise ValueError("Excesso não autorizado.")
        if not line.permitir_divisao and splits[line.id] > 1:
            raise ValueError("Fracionamento não autorizado.")
        subtotal = count * offer.preco_centavos
        gross[offer.entrega_id] += subtotal
        items.append({
            "linha_id": line.id, "oferta_id": offer.id, "entrega_id": offer.entrega_id,
            "sku": line.sku, "volumes": count, "quantidade": units, "subtotal_centavos": subtotal,
        })
    invoices = []
    for key, amount in sorted(gross.items()):
        if amount < groups[key].minimo_centavos:
            raise ValueError("Mínimo da remessa não atingido.")
        invoices.append(invoice(groups[key], amount))
    known = sum(bill["conhecido_centavos"] for bill in invoices)
    complete = all(bill["completo"] for bill in invoices)
    if source.orcamento_centavos is not None and known > source.orcamento_centavos:
        raise ValueError("Orçamento excedido.")
    shortages, excesses = [], []
    for line in source.linhas:
        diff = line.quantidade - served[line.id]
        if diff > 0:
            reasons = {rejection(line, o, source.data_referencia) for o in by_sku[line.sku]}
            if None in reasons:
                reasons.discard(None)
                eligible_offers = [o for o in by_sku[line.sku] if not rejection(line, o, source.data_referencia)]
                remaining_supply = sum(max(0, o.saldo_volumes - stock[o.id]) * o.embalagem for o in eligible_offers)
                budget_blocked = False
                if source.orcamento_centavos is not None and remaining_supply > 0:
                    remaining_budget = source.orcamento_centavos - known
                    for offer in eligible_offers:
                        if offer.saldo_volumes - stock[offer.id] < offer.minimo_volumes:
                            continue
                        before = gross[offer.entrega_id]
                        orig_inv = invoice(groups[offer.entrega_id], before)["conhecido_centavos"] if before else 0
                        min_step = max(offer.minimo_volumes, offer.multiplo)
                        if offer.saldo_volumes - stock[offer.id] >= min_step:
                            new_inv = invoice(groups[offer.entrega_id], before + min_step * offer.preco_centavos)["conhecido_centavos"]
                            if new_inv - orig_inv > remaining_budget:
                                budget_blocked = True
                                break
                if budget_blocked:
                    reasons.add("limite de orçamento")
                else:
                    reasons.add("saldo, lote, mínimo ou divisão")
                    if source.orcamento_centavos is not None:
                        reasons.add("limite de orçamento")
            shortages.append({"linha_id": line.id, "sku": line.sku, "quantidade": diff,
                              "motivo": ", ".join(sorted(reasons)) or "sem oferta elegível"})
        elif diff < 0:
            excesses.append({"linha_id": line.id, "sku": line.sku, "quantidade": -diff})
    return {
        "alocacoes": items, "pedidos": invoices, "faltas": shortages, "excessos": excesses,
        "conhecido_centavos": known, "total_centavos": known if complete else None,
        "bloqueios": (["Nenhum volume alocado."] if not items else [])
        + ([] if complete else ["Custos incompletos. Confira frete e demais despesas."]),
    }


def _steps(limit, offer):
    """Para saldos grandes, explorar extremos e frações, sem enumerar milhões de lotes."""
    step = offer.multiplo
    low, high = (offer.minimo_volumes + step - 1) // step, limit // step
    if high < low:
        return [0]
    if high - low <= 40:
        return [0, *(n * step for n in range(low, high + 1))]
    return [0, *(n * step for n in sorted({low, high - 1, high, *(low + i * (high - low) // 10
                                                               for i in range(1, 10))}))]


def _state_score(source: Scenario, lines: list[Line], groups: dict[str, Delivery], state: tuple) -> tuple:
    pairs, _, served, gross = state
    short = tuple(max(0, line.quantidade - served.get(line.id, 0)) for line in lines)
    bills = [invoice(groups[k], value) for k, value in gross.items()]
    cost = sum(bill["conhecido_centavos"] for bill in bills)
    invalid = any(value < groups[k].minimo_centavos for k, value in gross.items())
    over = source.orcamento_centavos is not None and cost > source.orcamento_centavos
    return over, invalid, short, any(not bill["completo"] for bill in bills), cost, pairs


def _pending_alternatives(
    source: Scenario, lines: list[Line], by_sku: dict[str, list[Offer]], groups: dict[str, Delivery],
    selected_pairs: tuple[tuple[str, str, int], ...],
) -> list[dict]:
    selected_ids = {(line_id, offer_id) for line_id, offer_id, _ in selected_pairs}
    alternatives = []
    for line in lines:
        for offer in by_sku[line.sku]:
            if rejection(line, offer, source.data_referencia):
                continue
            group = groups[offer.entrega_id]
            missing_costs = []
            if group.frete_centavos is None:
                missing_costs.append("frete")
            if group.outros_custos_centavos is None:
                missing_costs.append("outros_custos")
            if not missing_costs:
                continue
            # Verifica se mesmo na remessa máxima possível ainda há custo pendente.
            if (line.id, offer.id) in selected_ids:
                continue
            alternatives.append({
                "linha_id": line.id,
                "sku": line.sku,
                "oferta_id": offer.id,
                "entrega_id": offer.entrega_id,
                "fornecedor": group.fornecedor,
                "preco_centavos": offer.preco_centavos,
                "embalagem": offer.embalagem,
                "custos_pendentes": missing_costs,
                "motivo": "Oferta elegível com custos pendentes de confirmação.",
            })
    return alternatives


def _allocate_greedy(
    source: Scenario, lines: list[Line], by_sku: dict[str, list[Offer]], groups: dict[str, Delivery],
    banned_deliveries: set[str], *, mode: str = "unit", deadline_first: bool = False,
) -> tuple[tuple, dict, dict, dict]:
    stock, served, gross = defaultdict(int), defaultdict(int), defaultdict(int)
    pairs = []
    total = 0

    for line in lines:
        needed = line.quantidade
        candidates = [
            offer for offer in by_sku[line.sku]
            if offer.entrega_id not in banned_deliveries
            and not rejection(line, offer, source.data_referencia)
            and offer.saldo_volumes - stock[offer.id] > 0
        ]
        if not candidates:
            continue

        def rank_offer(offer: Offer) -> tuple:
            group = groups[offer.entrega_id]
            before = gross[group.id]
            avail = offer.saldo_volumes - stock[offer.id]
            lot = offer.multiplo * offer.embalagem
            cover = max((needed + lot - 1) // lot, (offer.minimo_volumes + offer.multiplo - 1) // offer.multiplo)
            max_fit = min(avail, cover * offer.multiplo, (needed + line.excesso_autorizado) // offer.embalagem)
            can_full = max_fit * offer.embalagem >= needed
            sample_count = max_fit - (max_fit % offer.multiplo)
            if sample_count < offer.minimo_volumes:
                sample_count = offer.minimo_volumes if avail >= offer.minimo_volumes else 0
            new_gross = before + sample_count * offer.preco_centavos
            inv_after = invoice(group, new_gross)
            complete_flag = 0 if inv_after["completo"] else 1
            if mode == "marginal" and sample_count > 0:
                orig = invoice(group, before)["conhecido_centavos"] if before else 0
                eff_unit = Decimal(inv_after["conhecido_centavos"] - orig) / max(1, min(needed, sample_count * offer.embalagem))
            else:
                eff_unit = Decimal(offer.preco_centavos) / offer.embalagem
            deadline_key = (offer.prazo_dias if offer.prazo_dias is not None else 10**12) if deadline_first else 0
            split_pref = 0 if (line.permitir_divisao or can_full) else 1
            return (complete_flag, split_pref, deadline_key, eff_unit, offer.id)

        candidates.sort(key=rank_offer)

        for offer in candidates:
            if not needed:
                break
            group = groups[offer.entrega_id]
            before = gross[group.id]
            original = invoice(group, before)["conhecido_centavos"] if before else 0
            lot = offer.multiplo * offer.embalagem
            cover = max((needed + lot - 1) // lot,
                        (offer.minimo_volumes + offer.multiplo - 1) // offer.multiplo)
            limit = min(offer.saldo_volumes - stock[offer.id],
                        cover * offer.multiplo,
                        (needed + line.excesso_autorizado) // offer.embalagem)
            chosen_count = 0
            for count in reversed(_steps(limit, offer)[1:]):
                value = before + count * offer.preco_centavos
                revised = total - original + invoice(group, value)["conhecido_centavos"]
                if source.orcamento_centavos is not None and revised > source.orcamento_centavos:
                    continue
                chosen_count = count
                gross[group.id] = value
                total = revised
                stock[offer.id] += count
                units = count * offer.embalagem
                served[line.id] += units
                needed = max(0, needed - units)
                pairs.append((line.id, offer.id, count))
                break
            if not line.permitir_divisao and chosen_count > 0:
                break

    return tuple(pairs), dict(stock), dict(served), dict(gross)


def _filter_failed_deliveries(
    source: Scenario, offers_by_id: dict[str, Offer], groups: dict[str, Delivery], state: tuple,
) -> tuple[tuple, dict, dict, dict]:
    pairs, _, _, gross = state
    failed = {d_id for d_id, val in gross.items() if val < groups[d_id].minimo_centavos}
    if not failed:
        return state
    kept_pairs = tuple(p for p in pairs if offers_by_id[p[1]].entrega_id not in failed)
    stock, served, new_gross = defaultdict(int), defaultdict(int), defaultdict(int)
    for line_id, offer_id, count in kept_pairs:
        offer = offers_by_id[offer_id]
        stock[offer_id] += count
        served[line_id] += count * offer.embalagem
        new_gross[offer.entrega_id] += count * offer.preco_centavos
    return kept_pairs, dict(stock), dict(served), dict(new_gross)


def _consolidate_deliveries(
    source: Scenario, lines: list[Line], by_sku: dict[str, list[Offer]], groups: dict[str, Delivery],
    offers_by_id: dict[str, Offer], state: tuple,
) -> tuple:
    """Tenta consolidar remessas com frete em remessas já ativas ou alternativas viáveis."""
    pairs, stock, served, gross = state
    if len(gross) <= 1:
        return state
    line_map = {line.id: line for line in lines}
    best_state = state
    best_key = _state_score(source, lines, groups, best_state)
    current_pairs = list(pairs)
    by_delivery = defaultdict(list)
    for idx, (line_id, offer_id, count) in enumerate(current_pairs):
        by_delivery[offers_by_id[offer_id].entrega_id].append((idx, line_id, offer_id, count))

    for d_id, entries in sorted(by_delivery.items()):
        delivery = groups[d_id]
        if not delivery.frete_centavos and not delivery.outros_custos_centavos:
            continue
        # Testa mover todas as linhas desta remessa para outras remessas já abertas (ou alternativas completas).
        trial_stock = dict(stock)
        trial_served = dict(served)
        trial_gross = dict(gross)
        removed_indices = {idx for idx, _, _, _ in entries}
        for _, line_id, offer_id, count in entries:
            offer = offers_by_id[offer_id]
            trial_stock[offer_id] -= count
            trial_served[line_id] -= count * offer.embalagem
            trial_gross[d_id] -= count * offer.preco_centavos
        if trial_gross.get(d_id, 0) == 0:
            trial_gross.pop(d_id, None)
        replacements = []
        moved_all = True
        for _, line_id, _, count in entries:
            line = line_map[line_id]
            needed = line.quantidade - trial_served.get(line_id, 0)
            if needed <= 0:
                continue
            already_has_line = any(
                idx not in removed_indices and p_line == line_id for idx, (p_line, _, _) in enumerate(current_pairs)
            )
            if already_has_line and not line.permitir_divisao:
                moved_all = False
                break
            placed = False
            alts = [
                o for o in by_sku[line.sku]
                if o.entrega_id != d_id and o.entrega_id in trial_gross
                and not rejection(line, o, source.data_referencia)
                and o.saldo_volumes - trial_stock.get(o.id, 0) >= o.minimo_volumes
            ]
            alts.sort(key=lambda o: (Decimal(o.preco_centavos) / o.embalagem, o.id))
            for alt in alts:
                avail = alt.saldo_volumes - trial_stock.get(alt.id, 0)
                lot = alt.multiplo * alt.embalagem
                cover = max((needed + lot - 1) // lot, (alt.minimo_volumes + alt.multiplo - 1) // alt.multiplo)
                limit = min(avail, cover * alt.multiplo, (needed + line.excesso_autorizado) // alt.embalagem)
                steps = _steps(limit, alt)[1:]
                if not steps:
                    continue
                alt_count = steps[-1]
                if alt_count * alt.embalagem < needed and not line.permitir_divisao:
                    continue
                trial_stock[alt.id] = trial_stock.get(alt.id, 0) + alt_count
                trial_served[line_id] = trial_served.get(line_id, 0) + alt_count * alt.embalagem
                trial_gross[alt.entrega_id] = trial_gross.get(alt.entrega_id, 0) + alt_count * alt.preco_centavos
                replacements.append((line_id, alt.id, alt_count))
                needed = max(0, needed - alt_count * alt.embalagem)
                if needed == 0 or not line.permitir_divisao:
                    placed = needed == 0
                    break
            if not placed:
                moved_all = False
                break
        if moved_all:
            new_pairs = tuple(
                [p for idx, p in enumerate(current_pairs) if idx not in removed_indices] + replacements
            )
            candidate_state = (new_pairs, trial_stock, trial_served, trial_gross)
            cand_key = _state_score(source, lines, groups, candidate_state)
            if cand_key < best_key:
                best_state = candidate_state
                best_key = cand_key
    return best_state


def _search_viable_greedy(
    source: Scenario, lines: list[Line], by_sku: dict[str, list[Offer]], groups: dict[str, Delivery],
) -> tuple[list[tuple], set[str]]:
    offers_by_id = {o.id: o for o in source.ofertas}
    candidates: list[tuple] = [((), {}, {}, {})]
    eliminated: set[str] = set()
    strategies = [("unit", False), ("marginal", False)]
    if any(o.prazo_dias is not None for o in source.ofertas):
        strategies.append(("marginal", True))

    for mode, deadline_first in strategies:
        queue: list[set[str]] = [set()]
        visited: set[frozenset[str]] = set()
        iterations = 0
        max_iterations = min(max(len(groups) + 2, 16), 96)

        while queue and iterations < max_iterations:
            banned = queue.pop(0)
            key = frozenset(banned)
            if key in visited:
                continue
            visited.add(key)
            iterations += 1

            state = _allocate_greedy(source, lines, by_sku, groups, banned, mode=mode, deadline_first=deadline_first)
            gross = state[3]
            failed = [d_id for d_id, val in gross.items() if val < groups[d_id].minimo_centavos]
            if not failed:
                candidates.append(state)
                consolidated = _consolidate_deliveries(source, lines, by_sku, groups, offers_by_id, state)
                if consolidated is not state:
                    candidates.append(consolidated)
                continue

            # Preserva solução parcial válida mesmo que parte das remessas tenha falhado.
            candidates.append(_filter_failed_deliveries(source, offers_by_id, groups, state))
            eliminated.update(failed)

            if len(failed) > 1 and iterations == 1:
                batch = banned | set(failed)
                if frozenset(batch) not in visited:
                    queue.append(batch)
            if len(failed) <= 15 and iterations < 25:
                worst = min(
                    failed,
                    key=lambda d: (
                        Decimal(gross[d]) / max(1, groups[d].minimo_centavos),
                        -(groups[d].minimo_centavos - gross[d]),
                        d,
                    ),
                )
                next_banned = banned | {worst}
            else:
                next_banned = banned | set(failed)
            if frozenset(next_banned) not in visited:
                queue.append(next_banned)

    return candidates, eliminated


def _large_plan(source: Scenario, lines: list[Line], by_sku: dict[str, list[Offer]], groups: dict[str, Delivery]) -> dict:
    """Heurística escalável com eliminação de inviáveis, redistribuição e respeito ao orçamento."""
    candidates, eliminated = _search_viable_greedy(source, lines, by_sku, groups)
    best_state = min(candidates, key=lambda s: _state_score(source, lines, groups, s))
    allocations = [
        {"linha_id": line_id, "oferta_id": offer_id, "volumes": count}
        for line_id, offer_id, count in best_state[0]
    ]
    plan = validate_plan(source, allocations)
    plan.update(objetivo="prioridade", prazo_maximo_dias=None, diferenca_centavos=None, dias_ganhos=None)
    pending_alts = _pending_alternatives(source, lines, by_sku, groups, best_state[0])
    return {
        "algoritmo": "prioridade-v1",
        "busca_limitada": True,
        "otimalidade_comprovada": False,
        "fornecedores_eliminados": sorted(groups[d].fornecedor for d in eliminated if d in groups),
        "alternativas_pendentes": pending_alts,
        "cenarios": [plan],
    }


def simulate(source: Scenario) -> dict:
    """Busca em feixe. Recalcula custos completos e preserva alternativas por prioridade."""
    groups = {delivery.id: delivery for delivery in source.entregas}
    by_sku = defaultdict(list)
    for offer in source.ofertas:
        by_sku[offer.sku].append(offer)
    for rows in by_sku.values():
        rows.sort(key=lambda o: (Decimal(o.preco_centavos) / o.embalagem, o.id))
    lines = sorted(source.linhas, key=lambda line: (line.prioridade, line.id))
    if len(lines) > 100 or sum(len(by_sku[line.sku]) for line in lines) > 300:
        return _large_plan(source, lines, by_sku, groups)
    # Cada estado contém pares alocados, volumes consumidos, quantidades e mercadorias.
    states = [((), {}, {}, {})]
    width = max(8, min(256, 800 // len(lines), 4000 // max(1, len(source.ofertas))))
    pruned = False

    def score(state):
        pairs, _, served, gross = state
        short = tuple(max(0, line.quantidade - served.get(line.id, 0)) for line in lines)
        bills = [invoice(groups[k], value) for k, value in gross.items()]
        cost = sum(bill["conhecido_centavos"] for bill in bills)
        invalid = any(value < groups[k].minimo_centavos for k, value in gross.items())
        over = source.orcamento_centavos is not None and cost > source.orcamento_centavos
        return over, invalid, short, any(not bill["completo"] for bill in bills), cost, pairs

    for line in lines:
        for offer in by_sku[line.sku]:
            if rejection(line, offer, source.data_referencia):
                continue
            choices = list(states)
            for pairs, stock, served, gross in states:
                filled = served.get(line.id, 0)
                if filled >= line.quantidade or (filled and not line.permitir_divisao):
                    continue
                limit = min(offer.saldo_volumes - stock.get(offer.id, 0),
                            (line.quantidade + line.excesso_autorizado - filled) // offer.embalagem)
                group = offer.entrega_id
                steps = _steps(limit, offer)
                pruned |= limit // offer.multiplo > 41
                for n in steps[1:]:
                    choices.append((
                        pairs + ((line.id, offer.id, n),),
                        {**stock, offer.id: stock.get(offer.id, 0) + n},
                        {**served, line.id: filled + n * offer.embalagem},
                        {**gross, group: gross.get(group, 0) + n * offer.preco_centavos},
                    ))
            if len(choices) > width:
                pruned = True
                choices.sort(key=score)
                # Reservar espaço para remessas que só atingem o mínimo com outras linhas.
                pending = [state for state in choices if any(
                    value < groups[k].minimo_centavos for k, value in state[3].items()
                )][:width // 4]
                choices = choices[:width] + [state for state in pending if state not in choices[:width]]
            states = choices

    if pruned:
        extra, _ = _search_viable_greedy(source, lines, by_sku, groups)
        existing_pairs = {s[0] for s in states}
        for cand in extra:
            if cand[0] not in existing_pairs:
                states.append(cand)
                existing_pairs.add(cand[0])

    offers = {o.id: o for o in source.ofertas}
    critical = {line.id for line in lines if line.prioridade == 1}
    def metrics(state):
        over, invalid, short, unknown, cost, pairs = score(state)
        delays = [(line_id, offers[key].prazo_dias) for line_id, key, _ in pairs]
        longest = max((days if days is not None else 10**12 for _, days in delays), default=0)
        urgent = max((days if days is not None else 10**12 for k, days in delays if k in critical), default=0)
        suppliers = len({groups[k].fornecedor for k in state[3]})
        return over, invalid, short, unknown, cost, (urgent, longest), suppliers, pairs

    ranked = sorted(metrics(state) for state in states)
    best = ranked[0]
    same = [m for m in ranked if m[:4] == best[:4]]
    within = [m for m in same if m[4] * 10_000 <= best[4] * (10_000 + source.tolerancia_bps)]
    fast = min(same, key=lambda m: (m[5], m[4], m[7]))
    balanced = min(within, key=lambda m: (m[5], m[6], m[4], m[7]))
    plans, seen = [], set()
    for name, m in (("menor_custo", best), ("equilibrado", balanced), ("mais_rapido", fast)):
        if m[7] in seen:
            continue
        seen.add(m[7])
        plan = validate_plan(source, [
            {"linha_id": key, "oferta_id": offer, "volumes": n} for key, offer, n in m[7]
        ])
        plan.update(objetivo=name, prazo_maximo_dias=m[5][1] if m[5][1] < 10**12 else None,
                    diferenca_centavos=m[4] - best[4] if not m[3] else None,
                    dias_ganhos=best[5][1] - m[5][1] if max(best[5][1], m[5][1]) < 10**12 else None)
        plans.append(plan)
    pending_alts = _pending_alternatives(source, lines, by_sku, groups, best[7])
    return {
        "algoritmo": "heuristica-v1",
        "busca_limitada": pruned,
        "otimalidade_comprovada": False,
        "alternativas_pendentes": pending_alts,
        "cenarios": plans,
    }
