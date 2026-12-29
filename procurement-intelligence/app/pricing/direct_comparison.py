"""Compara ofertas dos próprios arquivos, sem demanda de reposição."""
from collections import defaultdict
from datetime import date, datetime
from itertools import combinations
import re

from app.ingestion.pdf_extractor import Extracted
from app.ingestion.stock_tables import read_table
from app.matching.application_matcher import fitments, part_type
from app.matching.matcher_orchestrator import AUTO, assess
from app.matching.rule_matcher import identifiers
from app.models.schemas import ItemData, RawItem, Terms
from app.normalization.attribute_extractor import extract_attributes
from app.normalization.price_parser import parse_price
from app.normalization.text_normalizer import normalize
from app.pricing.price_comparator import as_offer, compare
from app.pricing.quick_purchase import MAX_OFFERS, POSITION_WORDS, reference_keys

TABLE_COLUMNS = {
    "sku": "codigo", "sku_fornecedor": "codigo", "preco": "preco_unitario",
    "saldo": "quantidade_disponivel", "estoque_disponivel": "quantidade_disponivel",
    "quantidade_cotada": "quantidade", "quantidade_por_embalagem": "conteudo", "cnpj_fornecedor": "cnpj",
}
TABLE_FIELDS = RawItem.model_fields.keys() - {"page", "row", "raw", "codigo_interno"}
DOCUMENT_COSTS = {"frete": "Frete", "desconto": "Desconto", "outros_custos": "Custos adicionais",
                  "minimo_pedido": "Pedido mínimo"}


def table_cnpj(value, source: str) -> str | None:
    if value is None or not str(value).strip():
        return None
    if type(value) in (int, float) and 0 <= value < 10**14 and int(value) == value:
        return str(int(value)).zfill(14)
    cnpj = re.sub(r"[./-]", "", str(value).strip())
    if not re.fullmatch(r"[0-9]{14}", cnpj):
        raise ValueError(f"{source}: informe um CNPJ de 14 dígitos.")
    return cnpj


def spreadsheet_rows(filename: str, data: bytes):
    for row in read_table(filename, data, {"descricao", "preco_unitario"}, aliases=TABLE_COLUMNS):
        fields = {name: str(value).strip() for name, value in row.fields.items() if value is not None}
        costs = {label: fields[key] for key, label in DOCUMENT_COSTS.items() if fields.get(key)}
        item = {key: fields[key] for key in TABLE_FIELDS if fields.get(key)}
        if not fields.get("descricao") and fields.get("impostos"):
            costs["Impostos"] = item.pop("impostos")
        cnpj = table_cnpj(row.fields.get("cnpj"), row.source)
        if not fields.get("descricao") and (item or not (costs or cnpj or fields.get("validade"))):
            raise ValueError(f"{row.source}: informe a descrição da peça.")
        currency = fields.get("moeda", "").upper()
        raw = RawItem(row=row.line, page=1, **item) if item else None
        yield raw, Terms(
            moeda=currency if currency in {"BRL", "USD", "EUR"} else None,
            frete=fields.get("frete"), validade=fields.get("validade"), cnpj_fornecedor=cnpj,
        ), row.worksheet, row.line, costs


def indexed_groups(items: list[ItemData]) -> list[list[int]]:
    """Conecta declarações de EAN ou marca e referência para conferir todo o grupo."""
    groups = []
    by_identifier = defaultdict(list)
    keys_by_item = []
    for index, item in enumerate(items):
        keys = {("referencia", *key) for key in reference_keys(item)}
        if item.ean_gtin and item.ean_gtin.isascii() and item.ean_gtin.isdecimal() and len(item.ean_gtin) in (8, 12, 13, 14):
            keys.add(("ean", item.ean_gtin))
        keys_by_item.append(keys)
        for key in keys:
            by_identifier[key].append(index)
    visited = set()
    for index in range(len(items)):
        if index in visited:
            continue
        group = [index]
        visited.add(index)
        for member in group:
            for key in keys_by_item[member]:
                for neighbor in by_identifier.pop(key, []):
                    if neighbor not in visited:
                        visited.add(neighbor)
                        group.append(neighbor)
        groups.append(sorted(group))
    return groups


def identity_issue(left: ItemData, right: ItemData) -> str | None:
    shared = set(identifiers(left, right)) & {"ean_gtin", "referencia"}
    if not shared:
        return "Confirme a identidade de todas as ofertas por EAN ou marca e referência."
    families = [part_type(item.original.descricao) for item in (left, right)]
    applications = [set(fitments(item.original.aplicacao or item.original.descricao)) for item in (left, right)]
    if all(families) and families[0] != families[1]:
        return "A família de peça diverge entre as ofertas."
    if any(applications) and applications[0] != applications[1]:
        return "Confira as aplicações descritas nas ofertas."
    declared = [normalize(item.original.aplicacao or "") for item in (left, right)]
    if not any(applications) and all(declared) and declared[0] != declared[1]:
        return "Confira as aplicações descritas nas ofertas."
    positions = [{POSITION_WORDS.get(word, word) for word in item.descricao_normalizada.split()}
                 for item in (left, right)]
    if any(positions[0] & axis != positions[1] & axis for axis in (
        {"dianteiro", "traseiro"}, {"esquerdo", "direito"},
    )):
        return "Confira a posição e o lado descritos nas ofertas."
    result = assess(left, right)
    if result["status"] != AUTO:
        return result["justificativa"] + "."
    if result["score_rapidfuzz"] < 0.7:
        return "As descrições divergem apesar do identificador coincidente."
    return None


def valid_until(value: str) -> date:
    if "/" in value:
        return datetime.strptime(value, "%d/%m/%Y").date()
    return date.fromisoformat(value.removesuffix(" 00:00:00"))


def apply_document_validity(offers: list[dict], declarations: list[str]) -> None:
    """Aplica uma validade geral comprovada e sinaliza conflitos com as linhas."""
    if not declarations:
        return
    try:
        dates = {valid_until(value) for value in declarations}
    except ValueError:
        dates = set()
    if len(dates) != 1:
        for offer in offers:
            offer["problema_validade"] = "Confira as validades gerais informadas na planilha."
        return
    document_date = dates.pop()
    for offer in offers:
        if not offer["validade"]:
            offer["validade"] = document_date.isoformat()
            continue
        try:
            consistent = valid_until(offer["validade"]) == document_date
        except ValueError:
            consistent = False
        if not consistent:
            offer["problema_validade"] = "A validade da oferta diverge da validade geral da planilha."


def nonzero_condition(value: str | None) -> bool:
    if not value or normalize(value) in {"gratis", "isento", "incluso", "inclusos", "sem frete"}:
        return False
    try:
        return parse_price(value) != 0
    except ValueError:
        return True


def may_affect_cost(offer) -> bool:
    """Identifica condições declaradas que podem alterar o menor preço anunciado."""
    return any(offer[key] for key in ("frete_rateado", "imposto_adicional", "desconto")) or any(
        nonzero_condition(offer[key]) for key in ("frete", "impostos")
    )


def comparison_issue(offers, items, today, suppliers_with_document_costs):
    if len(offers) == 1:
        return "Nenhuma outra oferta teve identidade confirmada para esta peça."
    if len({offer["fornecedor_id"] for offer in offers}) != len(offers):
        return "Há mais de uma oferta desta peça para o mesmo fornecedor."
    for left, right in combinations(items, 2):
        if issue := identity_issue(left, right):
            return issue
    if any(not offer["moeda"] or offer["preco_unitario"] is None or offer["preco_unitario"] <= 0 for offer in offers):
        return "Confira a moeda, a apresentação e o preço informado."
    if len({offer["moeda"] for offer in offers}) != 1:
        return "As ofertas têm moedas diferentes."
    unconfirmed_freight = any("frete rateado inválido" in item.avisos for item in items)
    document_costs = any(offer["fornecedor_id"] in suppliers_with_document_costs for offer in offers)
    if unconfirmed_freight or document_costs or (any(offer["custo_unitario_completo"] is None for offer in offers)
                                                and any(map(may_affect_cost, offers))):
        return "Confira frete, impostos, descontos e demais condições comerciais que podem alterar a melhor oferta."
    if len({item.quantidade_cotada for item in items}) != 1:
        return "Confira a quantidade de compra. As cotações indicam quantidades diferentes."
    for offer, item in zip(offers, items, strict=True):
        if issue := offer.get("problema_validade"):
            return issue
        quoted, available = item.quantidade_cotada, item.quantidade_disponivel
        if (item.original.quantidade and quoted is None) or (quoted is not None and quoted <= 0):
            return "Confira a quantidade cotada."
        if (item.original.quantidade_disponivel and available is None) or (
            available is not None and available < (quoted or 1)
        ):
            return "Confira a disponibilidade para a quantidade cotada."
        if value := offer["validade"]:
            try:
                if valid_until(value) < today:
                    return "Uma das ofertas está vencida."
            except ValueError:
                return "Confira a validade informada na cotação."
    return None


def compare_documents(documents: list[tuple[str, str, Extracted | bytes]], today: date):
    """Gera sugestões e preserva cada linha usada, inclusive os casos inconclusivos."""
    warnings = []
    items, offers = [], []
    supplier_cnpjs = defaultdict(set)
    documents_with_conditions = []
    suppliers_with_document_costs = set()
    count = 0
    for supplier, filename, source in documents:
        document_costs = []
        document_validity = []
        if isinstance(source, Extracted):
            rows = ((raw, source.termos, None, raw.row, {}) for raw in source.itens)
            warnings.extend(f"{supplier} ({filename}): {message}" for message in source.avisos)
        else:
            rows = spreadsheet_rows(filename, source)
        previous = len(items)
        supplier_id = normalize(supplier)
        for raw, terms, sheet, line, costs in rows:
            count += 1
            if count > MAX_OFFERS:
                raise ValueError(f"Envie cotações com até {MAX_OFFERS} linhas de dados ao todo.")
            cnpj = "".join(char for char in (terms.cnpj_fornecedor or "") if char in "0123456789")
            if len(cnpj) == 14:
                supplier_cnpjs[supplier_id].add(cnpj)
            for kind, declared in costs.items():
                document_costs.append({"tipo": kind, "valor": declared, "aba": sheet, "linha": line})
                if nonzero_condition(declared):
                    suppliers_with_document_costs.add(supplier_id)
            if raw is None:
                if terms.validade:
                    document_validity.append(terms.validade)
                    document_costs.append({"tipo": "Validade", "valor": terms.validade, "aba": sheet, "linha": line})
                continue
            data = extract_attributes(raw)
            items.append(data)
            offers.append({**as_offer(str(len(offers)), supplier_id, supplier, data, terms),
                           "arquivo": filename, "pagina": raw.page if isinstance(source, Extracted) else None,
                           "aba": sheet, "validade": terms.validade, "cnpj": terms.cnpj_fornecedor,
                           "imposto_adicional": terms.imposto_adicional, "desconto": terms.desconto})
        apply_document_validity(offers[previous:], document_validity)
        if len(items) == previous:
            warnings.append(f"{supplier} ({filename}): nenhuma oferta encontrada.")
        if document_costs:
            documents_with_conditions.append({"fornecedor": supplier, "arquivo": filename, "condicoes": document_costs})

    if any(len(cnpjs) > 1 for cnpjs in supplier_cnpjs.values()):
        raise ValueError("Confira os arquivos que informam mais de um CNPJ para o mesmo fornecedor.")
    declared_cnpjs = [cnpj for cnpjs in supplier_cnpjs.values() for cnpj in cnpjs]
    if len(set(declared_cnpjs)) != len(declared_cnpjs):
        raise ValueError("Há arquivos de fornecedores com o mesmo CNPJ. Envie apenas um arquivo por fornecedor.")
    for offer in offers:
        if not offer["cnpj"] and (cnpjs := supplier_cnpjs.get(offer["fornecedor_id"])):
            offer["cnpj"] = next(iter(cnpjs))

    orders = {}
    pending = []
    for group in indexed_groups(items):
        alternatives = [offers[index] for index in group]
        group_items = [items[index] for index in group]
        label = alternatives[0]["descricao_original"]
        if issue := comparison_issue(alternatives, group_items, today, suppliers_with_document_costs):
            pending.append({"produto": label, "motivo": issue, "ofertas": alternatives})
            continue
        recommendation = compare(alternatives)
        winner_id = recommendation.get("item_vencedor_id")
        if winner_id is None:
            pending.append({"produto": label, "motivo": recommendation["justificativa"], "ofertas": alternatives})
            continue
        winner = offers[int(winner_id)]
        order = orders.setdefault(winner["fornecedor_id"], {"fornecedor": winner["fornecedor"], "itens": []})
        order["itens"].append({"oferta": winner, "comparacao": recommendation, "ofertas": alternatives})
    return {"fornecedores": list(orders.values()), "pendencias": pending, "avisos": warnings,
            "documentos_com_condicoes": documents_with_conditions}
