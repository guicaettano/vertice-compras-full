"""Planejamento sem persistência para a compra rápida."""
import logging
import re
from collections import Counter, defaultdict
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from decimal import Decimal
from typing import Any
from urllib.parse import urlsplit

from rapidfuzz import fuzz

from app.config import Settings
from app.ingestion.pdf_extractor import Extracted
from app.llm import Assistant, RecommendationNote
from app.matching.application_matcher import fitments, part_type
from app.matching.candidate_generator import candidates
from app.matching.matcher_orchestrator import AUTO, assess
from app.matching.ml_matcher import MLMatcher
from app.matching.product_normalization import POSITIONS
from app.matching.rule_matcher import DASHED_REFERENCE, identifiers
from app.models.schemas import ItemData, RawItem, Terms
from app.normalization.attribute_extractor import extract_attributes
from app.normalization.text_normalizer import fold, normalize

logger = logging.getLogger(__name__)
MAX_DEMAND = 250
MAX_OFFERS = 1500
DEMAND_ROW = re.compile(r"(\d{1,5})(?:\s*[;|\t-]\s*|\s+)(\S.*)")
PDF_ROW = re.compile(r"(\d{1,3})\s+(\d{1,5})\s+(\S.*)")
PDF_HEADER = re.compile(r"item\s+qtd\.?\s+descri", re.I)
ALTERNATIVE = re.compile(r"\s+ou\s+", re.I)
COMMERCIAL_ALTERNATIVES = frozenset({"outra", "outra marca", "bar", "barato", "barata",
                                    "mais barato", "mais barata"})
POSITION_WORDS = POSITIONS | {"diant": "dianteiro", "dt": "dianteiro", "tras": "traseiro"}


@dataclass(frozen=True)
class Demand:
    number: int
    quantity: int
    description: str
    primary: str
    alternative: str
    item: ItemData


@dataclass(frozen=True)
class Quote:
    supplier: str
    filename: str
    extracted: Extracted


@dataclass(frozen=True)
class Offer:
    quote_index: int
    quote: Quote
    item: ItemData

    @property
    def stock_key(self) -> tuple[str, str]:
        raw = self.item.original
        return normalize(self.quote.supplier), fold(raw.codigo or raw.referencia or raw.descricao)

    @property
    def terms(self) -> Terms:
        return self.quote.extracted.termos


def load_demand(text: str, *, pdf: bool = False) -> list[Demand]:
    """Valida quantidades e preserva a descrição digitada ou extraída."""
    rows = []
    for line_number, raw in enumerate(text.splitlines(), 1):
        line = raw.strip()
        if not line:
            continue
        if pdf and (PDF_HEADER.match(line) or re.fullmatch(r"(?i)pedido(?: de autopeças)?|\d+\s*/\s*\d+", line)):
            continue
        match = (PDF_ROW if pdf else DEMAND_ROW).fullmatch(line)
        if not match:
            raise ValueError(f"Linha {line_number} do pedido: informe a quantidade inteira seguida da descrição.")
        if pdf:
            number, amount, description = match.groups()
            if int(number) != len(rows) + 1:
                raise ValueError("A numeração do pedido PDF tem lacunas ou está fora de ordem.")
        else:
            amount, description = match.groups()
        quantity = int(amount)
        if not quantity or not normalize(description) or len(description) > 1000:
            raise ValueError(f"Linha {line_number} do pedido: quantidade ou descrição inválida.")
        primary, *alternatives = ALTERNATIVE.split(description, maxsplit=1)
        primary = primary.strip()
        item = extract_attributes(RawItem(descricao=primary, unidade="UN", page=1, row=line_number))
        rows.append(Demand(len(rows) + 1, quantity, description, primary, alternatives[0] if alternatives else "", item))
        if len(rows) > MAX_DEMAND:
            raise ValueError(f"O pedido pode ter até {MAX_DEMAND} itens.")
    if not rows:
        raise ValueError("Nenhum item encontrado no pedido.")
    return rows


def reference_keys(item: ItemData) -> set[tuple[str, str]]:
    """Mantém a referência no escopo da marca confirmada."""
    if not item.marca or not item.referencia:
        return set()
    code = item.referencia
    variants = {code, code.replace("-", "")} if DASHED_REFERENCE.fullmatch(code) else {code}
    return {(item.marca, variant) for variant in variants}


def reference_suffixes(maker: str, code: str) -> tuple[str, str, str]:
    return f" {maker} {code}", f" {code} {maker}", f" {maker}{code}"


def pair_references(demand: Demand, offer: ItemData) -> ItemData:
    """Aproveita o sufixo inequívoco 'marca referência' ou 'referência marca'."""
    if demand.item.referencia or demand.item.marca:
        return demand.item
    primary = fold(demand.primary).strip()
    for maker, code in sorted(reference_keys(offer)):
        if primary.endswith(reference_suffixes(maker, code)):
            return demand.item.model_copy(update={"marca": maker, "referencia": offer.referencia})
    return demand.item


def technical_check(demand: Demand, offer: ItemData) -> str | None:
    """Aplica os sinais de família e aplicação explícitos disponíveis nos PDFs."""
    requested_family = part_type(demand.primary)
    quoted_family = part_type(offer.original.descricao)
    if requested_family and quoted_family and requested_family != quoted_family:
        return "A família de peça da oferta diverge do pedido."
    requested_words = {POSITION_WORDS.get(word, word) for word in demand.item.descricao_normalizada.split()}
    quoted_words = {POSITION_WORDS.get(word, word) for word in offer.descricao_normalizada.split()}
    for axis in ({"dianteiro", "traseiro"}, {"esquerdo", "direito"}):
        if requested_words & axis and requested_words & axis != quoted_words & axis:
            return "A posição ou o lado descrito na oferta precisa ser confirmado."
    requested_fits = fitments(demand.primary)
    quoted_fits = fitments(offer.original.aplicacao or offer.original.descricao)
    if requested_fits and not all(any(
        left.vehicle == right.vehicle and right.start <= left.start <= left.end <= right.end
        and set(left.versions) <= set(right.versions)
        for right in quoted_fits
    ) for left in requested_fits):
        return "A aplicação explícita do pedido precisa ser confirmada."
    return None


def commercial_issue(offer: Offer, quantity: int) -> str | None:
    item = offer.item
    if not offer.terms.moeda:
        return "Confirme a moeda na cotação."
    if item.preco_unitario_padronizado is None or item.preco_unitario_padronizado <= 0:
        return "Confirme o preço positivo e a unidade de venda na cotação."
    if item.quantidade_cotada is None or item.quantidade_cotada < quantity:
        return "A quantidade cotada não cobre o pedido ou não foi informada."
    if item.quantidade_cotada != item.quantidade_cotada.to_integral_value():
        return "Confirme a quantidade cotada em unidades inteiras de venda."
    if "quantidade disponível inválido" in item.avisos:
        return "Confirme o estoque, pois a quantidade disponível está ilegível."
    if item.quantidade_disponivel is not None and item.quantidade_disponivel < quantity:
        return "O estoque informado não cobre a quantidade do pedido."
    if (item.quantidade_disponivel is not None and
            item.quantidade_disponivel != item.quantidade_disponivel.to_integral_value()):
        return "Confirme o estoque em unidades inteiras de venda."
    return None


def offer_key(offer: Offer) -> tuple:
    """Detecta linhas repetidas com condições de venda divergentes."""
    item = offer.item
    return (item.descricao_normalizada, item.marca, item.referencia, item.unidade_padronizada,
            item.embalagem, item.quantidade_por_embalagem, item.preco_original,
            item.quantidade_cotada, item.quantidade_disponivel, tuple(item.avisos),
            item.original.aplicacao, item.impostos, item.frete_rateado, offer.terms.model_dump_json())


def review_note(settings: Settings, ordered: int, reasons: Counter) -> dict[str, str | None]:
    """A IA local resume pendências sem receber PDFs nem decidir alocações."""
    assistant = Assistant(settings)
    if not assistant.active:
        return {"status": "desativada", "analise": None}
    endpoint = urlsplit(assistant.url or "")
    if (endpoint.scheme not in {"http", "https"} or endpoint.hostname not in {"127.0.0.1", "::1"}
            or endpoint.username or endpoint.password or endpoint.query or endpoint.fragment):
        return {"status": "desativada", "analise": None}
    try:
        note = assistant.ask(
            "Em português do Brasil, resuma os próximos passos para conferir as pendências de compra. "
            "Use apenas as contagens e os motivos fornecidos. Não sugira itens, preços ou fornecedores.",
            {"itens_no_rascunho": ordered, "pendencias_por_motivo": dict(reasons)},
            RecommendationNote, trust_env=False,
        )
    except Exception as exc:
        logger.info("IA local de compra rápida indisponível: %s", type(exc).__name__)
        return {"status": "indisponivel", "analise": None}
    return {"status": "concluida", "analise": note.explicacao}


def plan(
    demands: Sequence[Demand], quotes: Sequence[Quote], settings: Settings,
    *, commercial_blocks: Callable[[Sequence[Offer]], Mapping[int, str]] | None = None,
) -> dict[str, Any]:
    """Cruza linhas do pedido e cotações, usando somente ofertas comprovadas no rascunho."""
    warnings = ["Seleção por preço de venda cotado. Confirme estoque, validade, impostos e frete antes da compra."]
    offers = []
    for quote_index, quote in enumerate(quotes):
        warnings.extend(f"{quote.supplier} ({quote.filename}): {message}" for message in quote.extracted.avisos)
        for row in quote.extracted.itens:
            offers.append(Offer(quote_index, quote, extract_attributes(row)))
        if len(offers) > MAX_OFFERS:
            raise ValueError(f"Envie cotações com até {MAX_OFFERS} itens ao todo.")
    blocked = commercial_blocks(offers) if commercial_blocks else {}

    by_stock = defaultdict(set)
    by_brand_ref = defaultdict(set)
    for index, offer in enumerate(offers):
        by_stock[offer.stock_key].add(offer_key(offer))
        for key in reference_keys(offer.item):
            by_brand_ref[key].add(index)

    # Reúne apenas pares pedido/oferta. Acrescenta referências literais que o ranking pode omitir.
    catalog = [(f"d{index}", "pedido", row.item) for index, row in enumerate(demands)]
    catalog.extend((f"o{index}", "cotacoes", offer.item) for index, offer in enumerate(offers))
    candidate_ids = defaultdict(set)
    for left, right in candidates(catalog, settings.cutoff, settings.top_n):
        candidate_ids[int(left[1:])].add(int(right[1:]))
    for index, row in enumerate(demands):
        primary = fold(row.primary)
        candidate_ids[index].update(offer_id for (brand, ref), matching in by_brand_ref.items()
                                    if primary.endswith(reference_suffixes(brand, ref))
                                    for offer_id in matching)

    try:
        classifier = MLMatcher(settings)
    except (ValueError, RuntimeError, OSError):
        classifier = None
        warnings.append("Classificador local indisponível nesta análise.")

    proposals: list[tuple[Demand, list[tuple[Offer, str]], str]] = []
    for index, row in enumerate(demands):
        eligible: dict[tuple[str, str], tuple[Offer, str]] = {}
        review: list[tuple[bool, float, str]] = []
        if row.alternative and normalize(row.alternative) not in COMMERCIAL_ALTERNATIVES:
            proposals.append((row, [], "Confirme a alternativa ou a restrição escrita após “ou” no pedido."))
            continue
        for offer_id in sorted(candidate_ids[index]):
            offer = offers[offer_id]
            requested = pair_references(row, offer.item)
            result = assess(requested, offer.item, model=classifier)
            shared = set(identifiers(requested, offer.item)) & {"referencia", "ean_gtin"}
            if not shared:
                review.append((False, result["score"], "Confirme a identidade por fabricante e referência ou EAN."))
                continue
            reason = technical_check(row, offer.item)
            if not reason and result["status"] != AUTO:
                reason = result["justificativa"] + "."
            if not reason and fuzz.WRatio(row.item.descricao_normalizada, offer.item.descricao_normalizada) < 70:
                reason = "A descrição diverge apesar da referência coincidente."
            if not reason and len(by_stock[offer.stock_key]) > 1:
                reason = "O mesmo código do fornecedor tem linhas de cotação com dados divergentes."
            if not reason:
                reason = blocked.get(offer_id) or commercial_issue(offer, row.quantity)
            if reason:
                review.append((True, result["score"], reason))
                continue
            proof = ("Mesmo EAN informado no pedido e na cotação." if "ean_gtin" in shared else
                     f"Mesmo fabricante e referência da peça: {offer.item.original.marca or offer.item.marca} "
                     f"{offer.item.original.referencia or offer.item.referencia}.")
            eligible.setdefault(offer.stock_key, (offer, proof))

        ranked = list(eligible.values())
        if len({offer.terms.moeda for offer, _ in ranked}) > 1:
            ranked = []
            reason = "As ofertas elegíveis têm moedas diferentes."
        else:
            reason = max(review)[2] if review else "Nenhuma linha correspondente foi localizada nas cotações."
            ranked.sort(key=lambda choice: (choice[0].item.preco_original, choice[0].quote_index,
                                            choice[0].item.original.page, choice[0].item.original.row))
        proposals.append((row, ranked, reason))

    planned = Counter(ranked[0][0].stock_key for _, ranked, _ in proposals if ranked)
    orders: dict[int, dict] = {}
    pending = []
    reasons: Counter = Counter()
    for row, ranked, reason in proposals:
        if ranked and planned[ranked[0][0].stock_key] > 1:
            ranked = []
            reason = "A mesma oferta atende mais de uma linha do pedido. Confirme a quantidade total dessas linhas."
        if not ranked:
            pending.append({"item": row.number, "quantidade": row.quantity, "descricao": row.description,
                            "motivo": reason})
            reasons[reason] += 1
            continue
        offer, proof = ranked[0]
        item = offer.item
        raw = item.original
        order = orders.setdefault(offer.quote_index, {
            "fornecedor": offer.quote.supplier, "arquivo_pdf": offer.quote.filename, "moeda": offer.terms.moeda,
            "frete_informado": offer.terms.frete, "subtotal": Decimal(0), "itens": [],
        })
        subtotal = item.preco_original * row.quantity
        order["subtotal"] += subtotal
        ranking = ("Menor preço por unidade de venda entre as ofertas elegíveis."
                   if len(ranked) > 1 else "Única oferta elegível localizada para a quantidade pedida.")
        stock = ("A quantidade cotada cobre o pedido. Estoque a confirmar." if item.quantidade_disponivel is None
                 else "A quantidade cotada e o estoque informado cobrem o pedido.")
        order["itens"].append({
            "item": row.number, "quantidade": row.quantity, "descricao": raw.descricao,
            "descricao_pedido": row.description, "codigo_pedido": raw.codigo or raw.referencia,
            "apresentacao": item.embalagem, "quantidade_por_embalagem": format(item.quantidade_por_embalagem, "f"),
            "preco_unitario": format(item.preco_original, "f"), "subtotal": format(subtotal, "f"),
            "pagina": raw.page, "linha": raw.row, "justificativas": [
                proof, f"Mesma apresentação de venda ({item.embalagem}, conteúdo {item.quantidade_por_embalagem} "
                f"{item.unidade_padronizada}).", ranking, stock,
            ],
        })
    for order in orders.values():
        order["subtotal"] = format(order["subtotal"], "f")
    return {"pedidos": list(orders.values()), "pendencias": pending, "avisos": warnings,
            "ia": review_note(settings, len(demands) - len(pending), reasons)}
