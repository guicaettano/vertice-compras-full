"""Comandos de compra sobre revisões imutáveis. A reposição governa a aprovação."""
import json
from copy import deepcopy
from datetime import datetime
from decimal import Decimal
from hashlib import sha256
from typing import Annotated, Literal

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, StringConstraints
from sqlalchemy import select
from sqlalchemy.orm import Session

from app import replenishment as operation
from app.models.entities import (
    CycleRevision, PurchaseCycle, QuotationRound, QuotationRoundSupplier, Replenishment,
    ReplenishmentSupplier, new_id, now,
)
from app.planning import Simulation, line_from_coverage
from app.storage.repositories import Conflict, Missing

Text = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=150)]
Note = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=4000)]
Quantity = Annotated[int, Field(strict=True, ge=0, le=999_999_999_999)]
Money = Annotated[Decimal, Field(ge=0, max_digits=14, decimal_places=2)]
Priority = Annotated[int, Field(strict=True, ge=1, le=5)]
Store = Literal["rr-motos", "rr-autopecas"]


class Input(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class Line(Input):
    simulacao: Simulation | None = None
    sku: str = Field(min_length=1, max_length=120)
    descricao: str = Field(min_length=1, max_length=1000)
    unidade: str = Field(min_length=1, max_length=40)
    saldo: Quantity
    alvo: Quantity
    entrada_elegivel: Quantity = 0
    quantidade: Quantity | None = None
    prioridade: Priority = 3
    origem: str = Field(default="manual", min_length=1, max_length=300)
    custo_referencia: Money | None = None
    marca: Text | None = None
    referencia: Text | None = None
    ean: Text | None = None
    aplicacao: str | None = Field(default=None, max_length=1000)
    prazo_maximo_dias: Quantity | None = None
    marca_obrigatoria: Text | None = None
    permitir_divisao: bool = True


class CycleInput(Input):
    model_config = ConfigDict(json_schema_extra={"examples": [{
        "loja_id": "rr-motos", "autor": "Operador", "modo": "manual",
        "linhas": [{"sku": "0001", "saldo": 2, "alvo": 10, "descricao": "Cabo de vela Uno Fire",
                    "marca": "Bosch", "referencia": "FX-20", "unidade": "UN"}],
    }]})
    loja_id: Store
    autor: Text
    modo: Literal["manual", "arquivo", "erp", "mensal", "cobertura"] = "manual"
    politica_versao: Literal[1] = 1
    orcamento: Money | None = None
    permitir_compra_parcial: bool = False
    linhas: list[Line] = Field(max_length=20_000)


class Command(Input):
    versao_esperada: int = Field(ge=1)
    versao_reposicao: int | None = Field(default=None, ge=1)
    autor: Text


class Reason(Command):
    motivo: Note


class Change(Reason):
    quantidade: Quantity | None = None
    prioridade: Priority | None = None
    excluida: bool | None = None


class LineChange(Input):
    sku: str = Field(min_length=1, max_length=120)
    quantidade: Quantity | None = None
    prioridade: Priority | None = None
    excluida: bool | None = None


class BatchChange(Reason):
    linhas: list[LineChange] = Field(min_length=1, max_length=20_000)


class Include(Reason):
    linha: Line


class OpenRound(Command):
    fornecedores_cnpj: list[Text] = Field(min_length=1, max_length=10)
    prazo: AwareDatetime
    condicoes: Note | None = None


class Calculate(Command):
    motivo: Note | None = None


class Resolve(Reason):
    acao: Literal["recusar", "revogar", "revisar"]
    identidade: Literal["mesma_peca", "alternativa", "diferentes", "insuficiente"] | None = None
    comparavel_comercialmente: bool | None = None
    autorizar_alternativa: bool = False
    publicar_vinculo: bool = False
    sku_solicitado: str | None = Field(default=None, min_length=1, max_length=120)


class SelectOffer(Reason):
    sku: str = Field(min_length=1, max_length=120)
    oferta_id: str | None = Field(default=None, pattern=r"^[a-f0-9]{32}$")


def digest(value) -> str:
    return sha256(json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def current(session: Session, cycle: PurchaseCycle) -> dict:
    return deepcopy(session.get(CycleRevision, (cycle.id, cycle.versao)).estado)


def save(session, cycle, state, actor, action, reason=None):
    cycle.versao += 1
    state["reposicao_id"] = cycle.reposicao_id
    state["rodada_id"] = cycle.rodada_id
    session.add(CycleRevision(ciclo_id=cycle.id, versao=cycle.versao, estado=state, autor=actor,
                              etapa=action, motivo=reason))
    session.flush()


def line_state(line):
    if line.simulacao:
        return line_from_coverage(line.model_dump(mode="json", exclude_none=True))
    suggested = max(0, line.alvo - line.saldo - line.entrada_elegivel)
    return {**line.model_dump(mode="json", exclude_none=True), "quantidade_sugerida": suggested,
            "quantidade": line.quantidade if line.quantidade is not None else suggested}


def find_cycle_for_key(session: Session, store: str, key: str, checksum: str):
    existing = session.scalar(select(PurchaseCycle).where(PurchaseCycle.chave == digest([store, key])))
    if existing:
        if existing.resumo != checksum:
            raise Conflict("A chave já está vinculada a outra leitura nesta loja.")
    return existing


def create_cycle(session: Session, payload: CycleInput, key: str, *, request_checksum=None, extras=None) -> PurchaseCycle:
    reading = payload.model_dump(mode="json")
    checksum = request_checksum or digest(reading)
    existing = find_cycle_for_key(session, payload.loja_id, key, checksum)
    if existing:
        return existing
    if any((payload.modo == "cobertura") != bool(row.simulacao) for row in payload.linhas):
        raise ValueError("O modo cobertura exige uma simulação por linha e não pode misturar modos.")
    if len({row.sku for row in payload.linhas}) != len(payload.linhas):
        raise ValueError("SKU duplicado na leitura. Confira a unidade e o cadastro da loja.")
    cycle = PurchaseCycle(loja_id=payload.loja_id, versao=0, leitura=reading, resumo=checksum,
                          chave=digest([payload.loja_id, key]))
    session.add(cycle)
    session.flush()
    state = {"linhas": [line_state(row) for row in payload.linhas], "fontes": [], "ofertas": [],
             "decisoes": [], "cenario": None, "fornecedores_cnpj": [], "avisos": [], **(extras or {})}
    save(session, cycle, state, payload.autor, "leitura")
    return cycle


def check_restock_validity(state):
    if state.get("modo_analise") != "plano_estoque":
        return
    expires = (state.get("proveniencia") or {}).get("valido_ate")
    if not expires or now() > datetime.fromisoformat(expires):
        raise Conflict("O plano de estoque está desatualizado. Recalcule no Estoque Operator e puxe uma nova demanda.")


def check_demand_completion(state):
    if (state.get("proveniencia") or {}).get("vendas_sem_produto_identificado"):
        raise Conflict("A lista é preliminar. Corrija as vendas sem produto identificado no ERP e refaça a análise.")


def check_demand_commercial_units(state):
    if any(line.get("unidade_demanda_nao_validada") and line["quantidade"] > 0 for line in state["linhas"]):
        raise Conflict("Há itens selecionados sem unidade confirmada para cotação. Confira as unidades no ERP ou retire esses itens da seleção.")


def check_restock_selection(lines):
    if any(line.get("bloqueio_plano") and line["quantidade"] > 0 for line in lines):
        raise Conflict("Há itens bloqueados pelo plano de estoque. Corrija o cadastro na origem e puxe uma nova demanda.")


def quotation_list_state(session, cycle):
    state = current(session, cycle)
    check_demand_completion(state)
    check_demand_commercial_units(state)
    if state.get("modo_analise") == "plano_estoque" and cycle.rodada_id:
        round_record = session.get(QuotationRound, cycle.rodada_id)
        if round_record and round_record.encerrada_em is None:
            revision = session.get(CycleRevision, (cycle.id, state["revisao_lista"])) if state.get("revisao_lista") else None
            if not revision:
                raise Conflict("A revisão congelada da rodada está indisponível.")
            check_restock_selection(revision.estado["linhas"])
            return revision.estado
    check_restock_validity(state)
    check_restock_selection(state["linhas"])
    return state


def update_line(item, changes):
    if "excluida" in changes:
        if changes["excluida"] and not item.get("excluida"):
            item["quantidade_antes_exclusao"] = item["quantidade"]
            changes["quantidade"] = 0
        elif changes["excluida"] is False and item.get("excluida") and "quantidade" not in changes:
            changes["quantidade"] = item.get("quantidade_antes_exclusao", item["quantidade_sugerida"])
    if item.get("excluida") and changes.get("quantidade") and "excluida" not in changes:
        changes["excluida"] = False
    if changes.get("quantidade") and changes.get("excluida"):
        raise ValueError("Uma linha excluída deve ficar com quantidade zero.")
    check_restock_selection([{**item, **changes}])
    item.update(changes)
    item["campos_ajustados"] = sorted(set(item.get("campos_ajustados", ())) | changes.keys())


def get_cycle(session, cycle_id):
    cycle = session.get(PurchaseCycle, cycle_id)
    if cycle is None:
        raise Missing("Ciclo de compra não encontrado.")
    return cycle


def linked(session, request_id):
    return session.scalar(select(PurchaseCycle).where(PurchaseCycle.reposicao_id == request_id))


def check(session, cycle, command):
    request = session.get(Replenishment, cycle.reposicao_id) if cycle.reposicao_id else None
    expected = request.versao if request else None
    if cycle.versao != command.versao_esperada or expected != command.versao_reposicao:
        raise Conflict(f"Recarregue a compra. Versão do ciclo {cycle.versao}, reposição {expected or 'ausente'}.")
    if request and request.status not in {operation.RECEBIDA, operation.EM_COTACAO, operation.PROPOSTA_PRONTA}:
        raise Conflict("A compra está aprovada. Invalide a aprovação antes de alterar a cotação.")
    return request


def view(session, cycle):
    state = current(session, cycle)
    request = session.get(Replenishment, cycle.reposicao_id) if cycle.reposicao_id else None
    status = request.status if request else (
        "em_revisao" if any(item["quantidade"] for item in state["linhas"]) else "sem_necessidade"
    )
    proposal = operation.latest_proposal(session, request) if request else None
    return {
        **state, "id": cycle.id, "versao": cycle.versao, "loja_id": cycle.loja_id, "status": status,
        "modo": cycle.leitura["modo"], "orcamento": cycle.leitura["orcamento"],
        "politica_versao": cycle.leitura["politica_versao"], "leitura_sha256": cycle.resumo,
        "criado_em": operation.iso(cycle.criado_em), "versao_reposicao": request.versao if request else None,
        "proposta_id": proposal.id if proposal else None,
        "aprovada": status in {operation.APROVADA, operation.CONFIRMADA, operation.ENTREGUE},
    }


def overlaps(session, cycle, lines):
    wanted = {line["sku"] for line in lines if line["quantidade"]}
    rows = session.execute(select(PurchaseCycle, Replenishment.status)
        .join(Replenishment, Replenishment.id == PurchaseCycle.reposicao_id)
        .where(PurchaseCycle.loja_id == cycle.loja_id, PurchaseCycle.id != cycle.id,
               Replenishment.status != operation.ENTREGUE))
    for other, status in rows:
        common = sorted(wanted.intersection(line["sku"] for line in current(session, other)["linhas"]
                                            if line["quantidade"]))
        if common:
            yield {"ciclo_id": other.id, "status": status, "skus": common}


def freeze(session, cycle, command):
    if check(session, cycle, command):
        return
    state = current(session, cycle)
    check_demand_completion(state)
    check_demand_commercial_units(state)
    check_restock_validity(state)
    check_restock_selection(state["linhas"])
    selected = [line for line in state["linhas"] if line["quantidade"]]
    if not selected:
        raise Conflict("Não há itens positivos para congelar.")
    state["sobreposicoes"] = list(overlaps(session, cycle, selected))
    # Visualização legada. Nenhuma decisão é reconstruída por load_demand.
    description = "\n".join(
        f"{line['quantidade']} {line['unidade']} {line['sku']} {line['descricao']}" for line in selected
    )
    request = Replenishment(id=new_id(), loja=cycle.loja_id, lista=description,
                            versao=0, status=operation.RECEBIDA)
    session.add(request)
    session.flush()
    operation.add_event(session, request, "receber_solicitacao", command.autor, origin="ciclo")
    cycle.reposicao_id = request.id
    state["revisao_lista"] = cycle.versao + 1
    save(session, cycle, state, command.autor, "congelar")


def revise(session, cycle, command):
    request = check(session, cycle, command)
    if not request:
        raise Conflict("A lista já está em revisão.")
    if request.status == operation.PROPOSTA_PRONTA:
        operation.add_event(session, request, "reabrir_cotacao", command.autor, note=command.motivo)
    if cycle.rodada_id:
        record = session.get(QuotationRound, cycle.rodada_id)
        if not record.encerrada_em:
            record.encerrada_em = now()
            record.resultado = "substituida"
            record.motivo_encerramento = command.motivo
            operation.add_event(session, request, "encerrar_rodada", command.autor, note=command.motivo)
    previous = current(session, cycle)
    state = {**previous, "fontes": [], "ofertas": [], "decisoes": [], "cenario": None, "selecao_manual": {},
             "fornecedores_cnpj": [], "avisos": ["Confira a lista e solicite novas respostas após o congelamento."],
             "reposicao_anterior": request.id}
    cycle.reposicao_id = cycle.rodada_id = None
    save(session, cycle, state, command.autor, "revisar_lista", command.motivo)


def open_round(session, cycle, command):
    request = check(session, cycle, command)
    if not request:
        raise Conflict("Congele a lista primeiro.")
    state = current(session, cycle)
    check_demand_completion(state)
    check_demand_commercial_units(state)
    check_restock_validity(state)
    check_restock_selection(state["linhas"])
    operation.check_action(request, "iniciar_rodada", command.versao_reposicao)
    if cycle.rodada_id and not session.get(QuotationRound, cycle.rodada_id).encerrada_em:
        raise Conflict("A reposição já tem uma rodada aberta.")
    cnpjs = [operation.supplier_cnpj(value) for value in command.fornecedores_cnpj]
    if len(set(cnpjs)) != len(cnpjs) or command.prazo <= now():
        raise ValueError("Use CNPJs distintos e prazo futuro com fuso.")
    suppliers = [session.get(ReplenishmentSupplier, cnpj) for cnpj in cnpjs]
    if not all(suppliers):
        raise ValueError("Selecione apenas fornecedores cadastrados.")
    record = QuotationRound(reposicao_id=request.id, prazo=command.prazo.isoformat(), condicoes=command.condicoes)
    session.add(record)
    session.flush()
    session.add_all(QuotationRoundSupplier(rodada_id=record.id, fornecedor_cnpj=s.cnpj,
                                            fornecedor=s.nome) for s in suppliers)
    cycle.rodada_id = record.id
    operation.add_event(session, request, "iniciar_rodada", command.autor)
    operation.add_event(session, request, "preparar_solicitacoes", "Vértice", origin="agente")
    state.update(fornecedores_cnpj=cnpjs, prazo=record.prazo, fontes=[], ofertas=[], decisoes=[],
                 cenario=None, encerrada=False, condicoes=command.condicoes)
    save(session, cycle, state, command.autor, "iniciar_rodada")
