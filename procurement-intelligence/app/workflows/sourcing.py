"""Normalização de respostas do piloto. Mantém os bytes originais e o local da evidência."""
from datetime import date, datetime
from decimal import Decimal
from hashlib import sha256
from types import SimpleNamespace
from zoneinfo import ZoneInfo

from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select

from app import quotation_rounds, replenishment as operation
from app.agents.memory.product_links import find_product_links
from app.ingestion.stock_tables import TableRow, read_table
from app.models.entities import (
    CycleRevision, CycleSource, PurchaseCycle, QuotationRound, QuotationRoundSupplier, Replenishment, new_id, now,
)
from app.normalization.attribute_extractor import extract_attributes
from app.normalization.price_parser import parse_price
from app.pricing.quick_purchase import MAX_OFFERS
from app.pricing.stock_matching import TECHNICAL_COLUMNS, metadata, stock_profile
from app.pricing.stock_replenishment import (
    RequisitionLine, SupplierOffer, match_offers, quantity, required_text, row_identity,
)
from app.storage.repositories import Conflict, Missing
from app.workflows.purchase_cycle import check, current, digest, save

REQUIRED = {"sku", "descricao", "unidade", "saldo", "preco"}
OPTIONAL = {"cnpj", "embalagem", "apresentacao", "marca", "referencia", "ean", "categoria", "aplicacao", "frete", "outros_custos",
            "minimo_pedido", "minimo_volumes", "multiplo", "prazo_dias", "validade", "sku_fornecedor",
            "moeda", "pagamento", "desconto", "quantidade", "observacoes", *TECHNICAL_COLUMNS}
ALIASES = {"codigo_interno": "sku", "preco_unitario": "preco", "estoque_disponivel": "saldo",
           "disponibilidade": "saldo", "quantidade_por_embalagem": "conteudo", "fabricante": "marca",
           "codigo_fornecedor": "sku_fornecedor", "descrição": "descricao"}
TERM_KEYS = {"frete", "outros_custos", "minimo_pedido", "prazo_dias", "desconto", "pagamento", "validade", "observacoes"}
MAX_ROUND_OFFERS = 10_000


class Terms(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True, allow_inf_nan=False)
    frete: Decimal | None = Field(None, ge=0, le=10**7, decimal_places=2)
    outros_custos: Decimal | None = Field(None, ge=0, le=10**7, decimal_places=2)
    minimo_pedido: Decimal | None = Field(None, ge=0, le=10**7, decimal_places=2)
    desconto: Decimal | None = Field(None, ge=0, le=10**7, decimal_places=2)
    prazo_dias: int | None = Field(None, ge=0, le=3650)
    validade: date | None = None
    pagamento: str | None = Field(None, max_length=200)
    observacoes: str | None = Field(None, max_length=1000)


def cost(row, field, *, limit=10**7):
    raw = metadata(row, field)
    if raw is None:
        return None
    value = parse_price(raw)
    if value is None or value < 0 or value > limit or value.as_tuple().exponent < -2:
        raise ValueError(f"{row.source}: confira o valor de {field} em BRL.")
    return format(value, ".2f")


def table_rows(filename, content, cnpj):
    rows = []
    for row in read_table(filename, content, REQUIRED, aliases=ALIASES):
        extras = row.fields.keys() - REQUIRED - OPTIONAL - {"conteudo"}
        if extras:
            raise ValueError("Colunas não reconhecidas: " + ", ".join(sorted(extras)))
        if metadata(row, "cnpj") and operation.supplier_cnpj(required_text(row, "cnpj", 18)) != cnpj:
            raise ValueError(f"{row.source}: CNPJ diferente do fornecedor selecionado.")
        sku, unit = row_identity(row)
        expiration = row.fields.get("validade")
        if isinstance(expiration, datetime):
            expiration = expiration.date().isoformat()
        if expiration:
            value = str(expiration).strip()
            expiration = datetime.strptime(value, "%d/%m/%Y").date().isoformat() if "/" in value else date.fromisoformat(value).isoformat()
        fields = {key: metadata(row, key, text_only=key in {"sku_fornecedor", "marca", "referencia", "ean"})
                  for key in OPTIONAL - {"cnpj", "embalagem", "quantidade"} if key not in {"validade", "frete", "outros_custos", "minimo_pedido", "desconto"}}
        for field in ("prazo_dias", "multiplo", "minimo_volumes"):
            if fields[field] is not None:
                fields[field] = quantity(row, field)
        package = metadata(row, "embalagem")
        if metadata(row, "conteudo"):
            presentation = package or fields.get("apresentacao")
            content_count = quantity(row, "conteudo")
            if package and package.isdigit() and int(package) != content_count:
                raise ValueError(f"{row.source}: embalagem e conteúdo indicam quantidades diferentes.")
            if presentation and presentation.isdigit():
                presentation = fields.get("apresentacao")
        else:
            content_count = quantity(row, "embalagem") if package and package.isdigit() else None
            presentation = fields.get("apresentacao") or (package if package and not package.isdigit() else None)
        amount = cost(row, "preco", limit=Decimal("999999999999.99"))
        rows.append({
            **{k: v for k, v in fields.items() if v is not None},
            "sku": sku, "unidade": unit, "descricao": required_text(row, "descricao", 1000),
            "frete": cost(row, "frete"), "outros_custos": cost(row, "outros_custos"),
            "minimo_pedido": cost(row, "minimo_pedido") or "0.00",
            "desconto": cost(row, "desconto"),
            "embalagem": content_count, "apresentacao": presentation,
            "saldo": quantity(row, "saldo") if metadata(row, "saldo") else None,
            "preco": amount if amount and Decimal(amount) > 0 else None,
            "validade": expiration or None, "linha": row.line, "aba": row.worksheet,
            "valores_originais": {key: value.isoformat() if isinstance(value, (date, datetime)) else value
                                  for key, value in row.fields.items()},
        })
        if len(rows) > MAX_OFFERS:
            raise ValueError(f"Envie até {MAX_OFFERS} ofertas por rodada.")
    if not rows:
        raise ValueError("A tabela não possui ofertas.")
    return {"linhas": rows, "cnpj": cnpj, "leitor": "tabela-v2"}


def pdf_rows(document, cnpj):
    extracted = document.extracted
    proof = quotation_rounds.issuer_evidence(extracted, cnpj, document.filename)
    terms = extracted.termos
    validity = datetime.strptime(terms.validade, "%d/%m/%Y").date().isoformat() if terms.validade else None
    rows = []
    for raw in extracted.itens:
        item = extract_attributes(raw)
        amount = item.quantidade_disponivel
        valid = amount is not None and amount >= 0 and amount == int(amount)
        unit_price = parse_price(raw.preco_unitario)
        package = item.quantidade_por_embalagem if raw.conteudo else None
        # Exigimos totais por remessa explícitos. Frete rateado e impostos incertos ficam em revisão.
        costs = TableRow(document.filename, raw.row, {"frete": terms.frete, "impostos": terms.impostos}, None)
        try:
            freight, other = cost(costs, "frete"), cost(costs, "impostos")
        except ValueError:
            freight = other = None
        if (extracted.avisos or terms.observacoes or raw.frete_rateado or raw.impostos or terms.desconto
                or terms.frete_rateado or terms.imposto_adicional or not validity or not raw.codigo):
            other = None
        if raw.preco_total and (not item.quantidade_cotada or not unit_price
                                or parse_price(raw.preco_total) != unit_price * item.quantidade_cotada):
            other = None
        rows.append({
            "sku": raw.codigo_interno or raw.codigo or f"pdf-{raw.page}-{raw.row}",
            "sku_fornecedor": raw.codigo, "descricao": raw.descricao, "marca": raw.marca,
            "referencia": raw.referencia, "ean": raw.ean, "unidade": raw.unidade or "?",
            "aplicacao": raw.aplicacao, "categoria": raw.categoria, "apresentacao": raw.embalagem,
            "embalagem": int(package) if package and package == int(package) else None, "saldo": int(amount) if valid else None,
            "preco": str(unit_price) if unit_price and unit_price.as_tuple().exponent >= -2 else None,
            "frete": freight, "outros_custos": other, "validade": validity, "moeda": terms.moeda,
            "prazo_dias": terms.prazo_dias, "pagamento": terms.condicoes_pagamento,
            "pagina": raw.page, "linha": raw.row,
            "valores_originais": raw.model_dump(mode="json"),
        })
    return {"linhas": rows, "cnpj": cnpj, "leitor": "pdf-v1", "emissor": proof,
            "extracao": extracted.model_dump(mode="json")}


def profile(row, filename, number, settings, *, demand=False):
    count = 1 if demand and row["unidade"].upper() == "UN" else row.get("embalagem")
    fields = {**row, "quantidade_por_embalagem": count,
              "embalagem": row.get("apresentacao") or ("avulso" if count == 1 else None)}
    source = TableRow(filename, number, fields, row.get("aba"))
    return stock_profile(source, (row["sku"], row["unidade"]), row["descricao"], settings)


def classify(lines, source, settings, terms=None):
    requests = []
    for number, line in enumerate(lines, 1):
        if not line["quantidade"]:
            continue
        p = profile(line, line["origem"], number, settings, demand=True)
        requests.append(RequisitionLine(p.key, line["descricao"], line["saldo"], line["alvo"],
                                        None, line["origem"], number, None, p))
    rows = [{**row, **(terms or {})} for row in source.evidencia["linhas"]]
    offers = [SupplierOffer(source.cnpj, int(Decimal(row["preco"] or 0) * 100), 1,
                            source.arquivo, row["linha"], row.get("aba"),
                            profile(row, source.arquivo, row["linha"], settings)) for row in rows]
    groups, limited = match_offers(requests, offers, {r.key[0] for r in requests}, settings)
    candidates = [[] for _ in offers]
    for i, group in enumerate(groups):
        for index, match in group.items():
            candidates[index].append((i, match))
    seen = set()
    result = []
    for index, row in enumerate(rows):
        matches = candidates[index]
        # O SKU da tabela identifica a necessidade, não comprova por si só a identidade.
        direct = [(i, m) for i, m in matches if requests[i].key[0] == row["sku"]]
        choices = direct or [
            (i, m) for i, m in matches if m.status == "automatico"
        ] or matches
        record = {**row, "cnpj": source.cnpj, "fonte_id": source.id, "arquivo": source.arquivo,
                  "id": new_id(), "sku_fornecedor": row.get("sku_fornecedor") or row["sku"],
                  "identidade": "indeterminada", "alternativa": "sem_evidencia",
                  "comparavel_comercialmente": False,
                  "status": "revisao", "motivo": "Sem associação inequívoca à lista congelada."}
        result.append(record)
        if len(choices) != 1:
            record["candidatos"] = [
                {"sku": requests[i].key[0], "descricao": requests[i].description, "matching": match.view(),
                 "atributos_normalizados": {"solicitado": normalized_identity(requests[i].profile),
                                             "ofertado": normalized_identity(offers[index].profile)}}
                for i, match in sorted(choices, key=lambda item: (-item[1].score, requests[item[0]].key[0]))[:10]
            ]
            continue
        i, match = choices[0]
        request = requests[i]
        record.update(sku=request.key[0], matching=match.view(), busca_limitada=i in limited,
                      versao_algoritmo="matching-estoque-v1", leitor=source.evidencia["leitor"])
        left = request.profile.product.item
        right = offers[index].profile.product.item
        normalized = {
            "solicitado": normalized_identity(request.profile),
            "ofertado": normalized_identity(offers[index].profile),
        }
        record.update(atributos_normalizados=normalized, assinatura_tecnica=digest(normalized))
        same = bool(left.ean_gtin and left.ean_gtin == right.ean_gtin or
                    left.marca and left.referencia and (left.marca, left.referencia) == (right.marca, right.referencia))
        if match.status == "bloqueado":
            soft = {"Marca divergente.", "Referência divergente.", "EAN/GTIN divergente."}
            alternative = bool(
                set(match.blocks).issubset(soft)
                and "Aplicação em comum identificada." in match.evidence
                and request.profile.family == offers[index].profile.family
                and request.profile.family is not None
                and left.especificacoes == right.especificacoes
            )
            record.update(status="revisao" if alternative else "bloqueada", motivo=" ".join(match.blocks),
                          alternativa="possivel" if alternative else "sem_evidencia")
            continue
        if not same or match.status != "automatico":
            record["motivo"] = " ".join(match.blocks) or "Confirme marca e referência ou EAN."
            continue
        record["identidade"] = "mesma"
        apply_comparability(record, request.key[1])
        if record["status"] == "elegivel":
            keys = {("sku", record["sku"]), ("externo", record["sku_fornecedor"])}
            if seen.intersection(keys):
                raise ValueError("Oferta ou saldo duplicado para o mesmo fornecedor.")
            seen.update(keys)
    return result


def apply_comparability(record, requested_unit):
    if record["embalagem"] != 1 or record["unidade"].upper() != requested_unit.upper():
        record.update(status="revisao", comparavel_comercialmente=False,
                      motivo="Confirme a equivalência de unidade e embalagem.")
    elif record.get("moeda", "BRL") != "BRL" or not record["preco"] or not record["saldo"]:
        record.update(status="revisao", comparavel_comercialmente=False,
                      motivo="Confirme moeda BRL, preço e quantidade disponível.")
    elif record["validade"] and date.fromisoformat(record["validade"]) < now().astimezone(ZoneInfo("America/Bahia")).date():
        record.update(status="bloqueada", comparavel_comercialmente=False, motivo="Oferta vencida.")
    else:
        incomplete = record["frete"] is None or record["outros_custos"] is None
        record.update(status="elegivel", comparavel_comercialmente=True, custo_incompleto=incomplete,
                      preco_normalizado=record["preco"],
                      motivo="Confira frete e demais custos." if incomplete else "Identidade e apresentação conferidas.")


def normalized_identity(profile):
    data = profile.product.item.model_dump(mode="json", exclude_none=True)
    return {**{field: data.get(field) for field in (
        "categoria", "marca", "referencia", "ean_gtin", "unidade_padronizada",
        "embalagem", "quantidade_por_embalagem", "especificacoes",
    )}, "aplicacao": profile.application, "veiculos": [
        vehicle.model_dump(mode="json") for vehicle in profile.product.vehicles
    ]}


def reuse_links(session, cycle, state, offers):
    links = {}
    for item in find_product_links(session, loja_id=cycle.loja_id):
        if item["tipo_relacao"] == "mesma_peca" and item["escopo"] == "loja_autorizada":
            links.setdefault((item["sku_interno"], item["fornecedor_cnpj"], item["codigo_externo"]), item)
    lines = {row["sku"]: row for row in state["linhas"]}
    for offer in offers:
        link = links.get((offer["sku"], offer["cnpj"], offer["sku_fornecedor"]))
        if not link or offer["status"] == "bloqueada" or not offer.get("assinatura_tecnica"):
            continue
        if offer["assinatura_tecnica"] != link["evidencias"].get("assinatura_tecnica"):
            offer["vinculo_suspenso_id"] = link["id"]
            continue
        apply_comparability(offer, lines[offer["sku"]]["unidade"])
        if offer["comparavel_comercialmente"]:
            offer.update(identidade="mesma", vinculo_id=link["id"])


def invalidate(session, request, state, author, reason):
    if request.status == operation.PROPOSTA_PRONTA:
        operation.add_event(session, request, "reabrir_cotacao", author, note=reason)
    state["cenario"] = None


def comparable_key(item):
    # Histórico informativo, sem concluir que o preço cotado foi pago.
    return tuple(item.get(field) for field in (
        "sku", "cnpj", "sku_fornecedor", "descricao", "marca", "referencia", "ean", "unidade",
        "embalagem", "frete", "outros_custos", "minimo_pedido", "multiplo", "pagamento", "prazo_dias",
    ))


def attach_history(session, cycle, offers):
    keys = {comparable_key(item): item["fonte_id"] for item in offers}
    history = {key: [] for key in keys}
    rows = session.execute(
        select(CycleRevision, Replenishment.status)
        .join(PurchaseCycle, PurchaseCycle.id == CycleRevision.ciclo_id)
        .outerjoin(Replenishment, Replenishment.id == PurchaseCycle.reposicao_id)
        .where(PurchaseCycle.loja_id == cycle.loja_id, CycleRevision.versao == PurchaseCycle.versao)
        .order_by(CycleRevision.criado_em.desc()).limit(100)
    )
    for revision, status in rows:
        state = revision.estado
        plan = state.get("cenario") or {}
        selected = {(item["fonte_id"], item["linha"]) for order in plan.get("pedidos", []) for item in order["itens"]}
        for previous in state["ofertas"]:
            key = comparable_key(previous)
            if key not in keys or len(history[key]) >= 5 or previous["status"] != "elegivel":
                continue
            if keys[key] == previous["fonte_id"]:
                continue
            source = session.get(CycleSource, previous["fonte_id"])
            bought = (source.id, previous["linha"]) in selected
            label = {operation.APROVADA: "aprovado", operation.CONFIRMADA: "confirmado",
                     operation.ENTREGUE: "entregue"}.get(status) if bought else None
            history[key].append({"preco": previous["preco"], "origem": label or "cotado",
                                 "criado_em": operation.iso(source.criado_em), "fonte_id": source.id})
    for item in offers:
        item["historico_precos"] = history[comparable_key(item)]


def receive(session, round_id, command, cnpj, filename, content, channel, evidence, settings, terms=None, reprocess=False):
    cycle = session.scalar(select(PurchaseCycle).where(PurchaseCycle.rodada_id == round_id))
    supplier = session.get(QuotationRoundSupplier, (round_id, cnpj))
    if not cycle or not supplier:
        raise Missing("Rodada ou fornecedor não encontrado.")
    state = current(session, cycle)
    checksum = sha256(content).hexdigest()
    active = next((item for item in state["fontes"] if item["cnpj"] == cnpj), None)
    terms = terms or {}
    if active and active["sha256"] == checksum and active.get("condicoes", {}) == terms and not reprocess:
        return cycle
    request = check(session, cycle, command)
    if any(item["sha256"] == checksum and item["cnpj"] != cnpj for item in state["fontes"]):
        raise Conflict("Os mesmos bytes já foram associados a outro fornecedor nesta rodada.")
    if active and not command.motivo:
        raise Conflict("Identifique a correção. Uma nova resposta substitui a anterior deste fornecedor.")
    source = session.scalar(select(CycleSource).where(CycleSource.rodada_id == round_id,
                            CycleSource.cnpj == cnpj, CycleSource.resumo == checksum))
    if not source:
        source = CycleSource(id=new_id(), rodada_id=round_id, cnpj=cnpj, arquivo=filename, resumo=checksum,
                             conteudo=content, canal=channel, evidencia=evidence)
        session.add(source)
    state["fontes"] = [item for item in state["fontes"] if item["cnpj"] != cnpj]
    parsing = evidence if reprocess else source.evidencia
    state["fontes"].append({"id": source.id, "arquivo": source.arquivo, "cnpj": cnpj, "sha256": checksum,
                            "canal": channel, "tamanho": len(content), "linhas": len(parsing["linhas"]),
                            "condicoes": terms, "leitor": parsing["leitor"]})
    if (sum(item["linhas"] for item in state["fontes"]) > MAX_ROUND_OFFERS or
            sum(item["tamanho"] for item in state["fontes"]) > quotation_rounds.MAX_ROUND_BYTES):
        raise ValueError("A rodada aceita até 10.000 ofertas e 50 MB de documentos ativos.")
    normalized_source = SimpleNamespace(id=source.id, arquivo=source.arquivo, cnpj=source.cnpj,
                                        canal=source.canal, evidencia=parsing)
    offers = classify(state["linhas"], normalized_source, settings, terms)
    reuse_links(session, cycle, state, offers)
    attach_history(session, cycle, offers)
    state["ofertas"] = [item for item in state["ofertas"] if item["cnpj"] != cnpj] + offers
    old_ids = {item["id"] for item in current(session, cycle)["ofertas"] if item["cnpj"] == cnpj}
    state["selecao_manual"] = {sku: value for sku, value in (state.get("selecao_manual") or {}).items()
                               if value["oferta_id"] not in old_ids}
    state["decisoes"] = [item for item in state["decisoes"] if item["cnpj"] != cnpj]
    for item in offers:
        if item["status"] != "elegivel":
            item.update(status_original=item["status"], motivo_original=item["motivo"],
                        identidade_original=item["identidade"], alternativa_original=item["alternativa"])
            state["decisoes"].append({"id": item["id"], "tipo": item["status"], "motivo": item["motivo"],
                                      "sku": item["sku"], "cnpj": cnpj, "estado": "aberta",
                                      "fonte_id": source.id, "linha": item["linha"]})
        item["rascunho"] = (f"Podem confirmar preço, frete, saldo, prazo e validade para "
                             f"{item['descricao']} (código {item['sku_fornecedor']})?")
    invalidate(session, request, state, command.autor, command.motivo)
    record = session.get(QuotationRound, round_id)
    record.encerrada_em = record.resultado = record.proposta_id = record.motivo_encerramento = None
    state["encerrada"] = False
    supplier.resposta = "com_" + channel
    supplier.respondida_em = now()
    operation.add_event(session, request, "registrar_contato", command.autor,
                        note=f"Resposta {cnpj} · {filename} · {checksum}")
    save(session, cycle, state, command.autor, "corrigir" if active else "receber", command.motivo)
    return cycle
