"""Proposta estruturada anexada ao evento legado e arquivos restritos à aprovação vigente."""
import json
from collections import defaultdict
from decimal import Decimal
from hashlib import sha256
from io import BytesIO
from zipfile import ZIP_DEFLATED, ZipFile

from openpyxl import Workbook
from openpyxl.cell.cell import ILLEGAL_CHARACTERS_RE
from sqlalchemy import select

from app import replenishment as operation
from app.agents.memory.repository import is_valid_memory
from app.models.entities import (
    AgentProductLink, CycleExport, CycleSource, QuotationRound, QuotationRoundSupplier, ReplenishmentEvent, now,
)
from app.planning import allocate
from app.storage.repositories import Conflict
from app.workflows.purchase_cycle import check, current, digest, linked, overlaps, save
from app.workflows.sourcing import invalidate


def scenario(cycle, state):
    rejected = {decision["id"] for decision in state["decisoes"]
                if decision["estado"] == "recusada" or decision.get("comparavel_comercialmente") is False}
    locked = state.get("selecao_manual") or {}
    candidates = [offer for offer in state["ofertas"] if offer["status"] == "elegivel" and offer["id"] not in rejected]
    eligible = [offer for offer in candidates
                if offer["sku"] not in locked or locked[offer["sku"]]["oferta_id"] == offer["id"]]
    plan = allocate(
        state["linhas"],
        eligible,
        cycle.leitura["orcamento"],
        permitir_compra_parcial=bool(cycle.leitura.get("permitir_compra_parcial", False)),
    )
    offers = {(item["cnpj"], item["sku"]): item for item in eligible}
    lines = {line["sku"]: line for line in state["linhas"]}
    selected_skus = set()
    for order in plan["pedidos"]:
        for item in order["itens"]:
            offer = offers[order["cnpj"], item["sku"]]
            selected_skus.add(item["sku"])
            item.update(sku_fornecedor=offer["sku_fornecedor"], descricao=offer["descricao"],
                        oferta_id=offer["id"], marca=offer.get("marca"),
                        unidade=offer["unidade"], validade=offer["validade"], prazo_dias=offer.get("prazo_dias"),
                        pagamento=offer.get("pagamento"), fonte_id=offer["fonte_id"], linha=offer["linha"],
                        pagina=offer.get("pagina"), justificativas=offer["matching"]["evidencias"],
                        descricao_pedido=lines[item["sku"]]["descricao"], apresentacao=offer["unidade"],
                        preco_unitario=item["preco"], codigo_pedido=offer["sku_fornecedor"])
    if missing := set(locked) - selected_skus:
        plan["bloqueios"].append("As condições comerciais impedem atender à seleção de " + ", ".join(sorted(missing)) + ".")
    for shortage in plan["faltas"]:
        shortage["descricao"] = lines[shortage["sku"]]["descricao"]
    plan["economia_estimada"] = comparable_savings(plan, offers, candidates, lines)
    return plan


def comparable_savings(plan, selected, candidates, lines):
    """Mede a diferença para a próxima oferta completa de cada linha com condições iguais."""
    if plan.get("total") is None or plan["bloqueios"]:
        return None
    grouped = defaultdict(list)
    for candidate in candidates:
        grouped[candidate["sku"]].append(candidate)
    reference_total = actual_total = Decimal(0)
    comparable = 0
    for order in plan["pedidos"]:
        for item in order["itens"]:
            sku = item["sku"]
            amount = lines[sku]["quantidade"]
            chosen = selected[order["cnpj"], sku]
            if item["quantidade"] != amount or not no_extra_cost(chosen) or chosen["embalagem"] != 1:
                continue
            alternatives = [Decimal(other["preco"]) for other in grouped[sku]
                            if other["cnpj"] != chosen["cnpj"] and no_extra_cost(other)
                            and other["saldo"] >= amount and other["embalagem"] == 1
                            and amount >= other.get("minimo_volumes", 1) and amount % other.get("multiplo", 1) == 0
                            and other.get("identidade") == chosen.get("identidade") == "mesma"
                            and all(other.get(field) == chosen.get(field) for field in (
                                "unidade", "prazo_dias", "pagamento", "validade", "marca",
                            ))]
            if not alternatives:
                continue
            reference_total += min(alternatives) * amount
            actual_total += Decimal(item["subtotal"])
            comparable += 1
    return {"valor": f"{reference_total - actual_total:.2f}", "referencia": f"{reference_total:.2f}",
            "itens_comparados": comparable} if comparable else None


def no_extra_cost(offer):
    return all(offer.get(field) is not None and not Decimal(offer[field]) for field in ("frete", "outros_custos")) and (
        not any(Decimal(offer.get(field) or 0) for field in ("minimo_pedido", "desconto"))
    )


def choose_offer(session, cycle, command):
    request = check(session, cycle, command)
    if not request or not cycle.rodada_id:
        raise Conflict("Abra uma rodada antes de escolher ofertas.")
    state = current(session, cycle)
    locked = state.setdefault("selecao_manual", {})
    if command.oferta_id is None:
        if command.sku not in locked:
            return
        del locked[command.sku]
    else:
        offer = next((item for item in state["ofertas"] if item["id"] == command.oferta_id), None)
        rejected = any(row["id"] == command.oferta_id and row["estado"] == "recusada" for row in state["decisoes"])
        if not offer or offer["status"] != "elegivel" or offer["sku"] != command.sku or rejected:
            raise Conflict("Escolha uma oferta comercialmente elegível para este SKU.")
        if locked.get(command.sku, {}).get("oferta_id") == command.oferta_id:
            return
        locked[command.sku] = {"oferta_id": command.oferta_id, "autor": command.autor, "motivo": command.motivo}
    invalidate(session, request, state, command.autor, command.motivo)
    if state.get("encerrada"):
        state["cenario"] = scenario(cycle, state)
    save(session, cycle, state, command.autor, "selecionar_oferta", command.motivo)


def calculate(session, cycle, command):
    request = check(session, cycle, command)
    if not cycle.rodada_id:
        raise Conflict("Abra uma rodada antes de calcular.")
    state = current(session, cycle)
    record = session.get(QuotationRound, cycle.rodada_id)
    waiting = set(state["fornecedores_cnpj"]) - {s["cnpj"] for s in state["fontes"]}
    if waiting and not (command.motivo or record.motivo_encerramento):
        raise Conflict("Há fornecedores sem resposta. Informe o motivo para encerrar antecipadamente.")
    plan = scenario(cycle, state)
    if state["cenario"] == plan:
        return
    invalidate(session, request, state, command.autor, "Cenário alterado.")
    if not record.encerrada_em:
        operation.add_event(session, request, "encerrar_rodada", command.autor, note=command.motivo)
        record.encerrada_em = now()
        record.motivo_encerramento = command.motivo
        record.resultado = "cenario" if plan["pedidos"] else "sem_ofertas_elegiveis"
    state.update(cenario=plan, encerrada=True, sem_retorno=sorted(waiting))
    save(session, cycle, state, command.autor, "calcular_cenario", command.motivo)


def validate(session, cycle, state):
    plan = state["cenario"]
    if not plan or not plan["pedidos"] or plan["bloqueios"]:
        raise Conflict("Confira os bloqueios e recalcule uma proposta não vazia dentro do orçamento.")
    recomputed = scenario(cycle, state)
    if "mercadoria" not in plan:
        # Aprovações históricas foram assinadas antes dos novos campos informativos.
        recomputed = project_shape(recomputed, plan)
    if plan != recomputed:
        raise Conflict("As condições da oferta mudaram. Recalcule a proposta.")
    selected = {(order["cnpj"], item["sku"]) for order in plan["pedidos"] for item in order["itens"]}
    for offer in state["ofertas"]:
        if offer.get("vinculo_id") and (offer["cnpj"], offer["sku"]) in selected:
            link = session.get(AgentProductLink, offer["vinculo_id"])
            if not link or not is_valid_memory(link.validade_ate, link.revogado_em):
                raise Conflict("Uma equivalência usada deixou de vigorar. Reprocesse a cotação e confira a proposta.")
    for item in state["fontes"]:
        source = session.get(CycleSource, item["id"])
        if not source or (source.rodada_id, source.cnpj, sha256(source.conteudo).hexdigest()) != (
                cycle.rodada_id, item["cnpj"], item["sha256"]):
            raise Conflict("As fontes não conferem com o cenário.")
    if any(other["status"] in {operation.APROVADA, operation.CONFIRMADA}
           for other in overlaps(session, cycle, state["linhas"])):
        raise Conflict("Há um pedido aprovado ou confirmado com SKU coincidente. Confira a sobreposição.")


def project_shape(recomputed, reference):
    if isinstance(reference, dict) and isinstance(recomputed, dict):
        return {key: project_shape(value, reference[key]) for key, value in recomputed.items() if key in reference}
    if isinstance(reference, list) and isinstance(recomputed, list) and len(reference) == len(recomputed):
        return [project_shape(value, element) for value, element in zip(recomputed, reference, strict=True)]
    return recomputed


def propose(session, cycle, command):
    request = check(session, cycle, command)
    state = current(session, cycle)
    validate(session, cycle, state)
    if request.status == operation.PROPOSTA_PRONTA:
        return
    operation.check_action(request, "salvar_proposta", command.versao_reposicao)
    plan = state["cenario"]
    orders = []
    suppliers = {item.fornecedor_cnpj: item.fornecedor for item in session.scalars(
        select(QuotationRoundSupplier).where(QuotationRoundSupplier.rodada_id == cycle.rodada_id))}
    for order in plan["pedidos"]:
        cnpj = order["cnpj"]
        source = next(f for f in state["fontes"] if f["cnpj"] == cnpj)
        orders.append({**order, "fornecedor": suppliers[cnpj], "fornecedor_cnpj": cnpj, "moeda": "BRL",
                       "arquivo_pdf": source["arquivo"], "frete_informado": order["frete"],
                       "subtotal": str(sum(Decimal(item["subtotal"]) for item in order["itens"]))})
    report = {
        "ciclo_id": cycle.id, "revisao_lista": state["revisao_lista"], "rodada_id": cycle.rodada_id,
        "versao_ciclo": cycle.versao + 1, "sha256": digest([cycle.resumo, state]),
        "pedidos": orders, "pendencias": plan["faltas"], "cenario": plan,
        "totais_pecas": {"BRL": str(sum(Decimal(order["subtotal"]) for order in orders))},
        "avisos": [f"Total com despesas R$ {plan['total']}. Confira esta compra estruturada no Vértice."],
        "fornecedores_sem_retorno": [{"fornecedor": suppliers[c], "fornecedor_cnpj": c} for c in state["sem_retorno"]],
    }
    proposal = operation.add_event(session, request, "salvar_proposta", command.autor, proposal=report)
    session.get(QuotationRound, cycle.rodada_id).proposta_id = proposal.id
    save(session, cycle, state, command.autor, "salvar_proposta")


def validate_linked(session, proposal):
    cycle = linked(session, proposal.reposicao_id)
    if cycle is None:
        return False
    report = proposal.proposta or {}
    state = current(session, cycle)
    if (report.get("versao_ciclo") != cycle.versao or report.get("ciclo_id") != cycle.id
            or report.get("sha256") != digest([cycle.resumo, state]) or report.get("cenario") != state["cenario"]):
        raise Conflict("A proposta foi substituída. Confira a versão atual.")
    validate(session, cycle, state)
    return True


def repeated_approval(session, request, payload):
    if payload.tipo != "aprovar_proposta" or request.status != operation.APROVADA or not linked(session, request.id):
        return False
    last = session.scalar(select(ReplenishmentEvent).where(
        ReplenishmentEvent.reposicao_id == request.id, ReplenishmentEvent.versao == request.versao))
    return bool(last and last.tipo == "aprovar_proposta" and payload.versao == request.versao - 1
                and payload.proposta_id and payload.proposta_id.hex == last.proposta_aprovada_id
                and payload.autor == last.autor and payload.nota == last.nota
                and last.aprovacao == payload.model_dump(include={
                    "aprovador", "condicoes_aprovadas", "condicoes_conferidas", "ciente_das_pendencias"}))


def spreadsheet(rows, *, worksheets=None):
    workbook = Workbook()
    for title, data in (("Compra", rows), *(worksheets or {}).items()):
        sheet = workbook.active if title == "Compra" else workbook.create_sheet()
        sheet.title = title
        for index, row in enumerate(data, 1):
            for column, value in enumerate(row, 1):
                cell = sheet.cell(index, column)
                if isinstance(value, str):
                    cell.value = ILLEGAL_CHARACTERS_RE.sub("", value)
                    cell.data_type = "s"
                else:
                    cell.value = value
    data = BytesIO()
    workbook.save(data)
    workbook.close()
    return data.getvalue()


def generate(session, proposal, approval):
    report = proposal.proposta
    cycle = linked(session, proposal.reposicao_id)
    if not cycle:
        return
    state = current(session, cycle)
    plan = state["cenario"]
    headers = [["Loja", cycle.loja_id], ["Ciclo", cycle.id], ["Revisão", state["revisao_lista"]],
               ["Proposta", proposal.id]]
    supplier_files = {}

    def store(destination, content):
        session.add(CycleExport(proposta_id=proposal.id, destino=destination, aprovacao_id=approval.id,
                                resumo=sha256(content).hexdigest(), conteudo=content))

    for order in plan["pedidos"]:
        name = next(item["fornecedor"] for item in report["pedidos"] if item["cnpj"] == order["cnpj"])
        rows = headers + [["Fornecedor", name, "CNPJ", order["cnpj"]],
                          ["SKU", "Código ofertado", "Descrição", "Marca", "Volumes", "Unidade", "Conteúdo", "Quantidade",
                           "Preço BRL", "Subtotal BRL", "Validade", "Prazo (dias)", "Pagamento"]]
        for item in order["itens"]:
            rows.append([item["sku"], item["sku_fornecedor"], item["descricao"], item.get("marca"), item["volumes"], item["unidade"],
                         item["embalagem"], item["quantidade"], Decimal(item["preco"]), Decimal(item["subtotal"]),
                         item["validade"], item["prazo_dias"], item["pagamento"]])
        rows.extend([["Mercadoria", Decimal(order.get("mercadoria", order["subtotal"]))],
                     ["Frete", Decimal(order["frete"])], ["Desconto", Decimal(order.get("desconto", 0))],
                     ["Outros custos", Decimal(order["outros_custos"])],
                     ["Total BRL", Decimal(order["subtotal"])]])
        content = spreadsheet(rows)
        supplier_files[order["cnpj"]] = content
        store(order["cnpj"], content)
    archive = BytesIO()
    with ZipFile(archive, "w", compression=ZIP_DEFLATED) as package:
        for supplier, content in supplier_files.items():
            package.writestr(f"pedido-{supplier}.xlsx", content)
    store("todos", archive.getvalue())
    shortages = [["SKU", "Descrição", "Falta", "Motivo"]] + [
        [s["sku"], s["descricao"], s["quantidade"], s["motivo"]] for s in plan["faltas"]]
    store("faltas", spreadsheet(headers + shortages))
    budget = cycle.leitura["orcamento"]
    rows = headers + [["Total BRL", Decimal(plan["total"])], ["Orçamento restante",
                       Decimal(budget) - Decimal(plan["total"]) if budget is not None else "Sem limite declarado"],
                      ["CNPJ", "SKU", "Quantidade", "Preço BRL", "Fonte", "Linha"]]
    for order in plan["pedidos"]:
        rows.extend([order["cnpj"], item["sku"], item["quantidade"], Decimal(item["preco"]),
                     item["fonte_id"], item["linha"]] for item in order["itens"])
    comparative = [["SKU", "CNPJ", "Código ofertado", "Descrição da oferta", "Marca", "Unidade", "Conteúdo",
                    "Preço informado", "Saldo", "Situação", "Motivo", "Fonte", "Página", "Aba", "Linha"]]
    comparative.extend([
        item["sku"], item["cnpj"], item["sku_fornecedor"], item["descricao"], item.get("marca"), item["unidade"],
        item["embalagem"], Decimal(item["preco"]) if item["preco"] else None, item["saldo"], item["status"],
        item["motivo"], item["fonte_id"], item.get("pagina"), item.get("aba"), item["linha"],
    ] for item in state["ofertas"])
    store("interno", spreadsheet(rows + shortages, worksheets={"Comparativo": comparative}))
    store("auditoria", json.dumps({"estado": state, "proposta": report, "aprovacao": approval.aprovacao,
                                    "evento": approval.id}, ensure_ascii=False).encode())
