"""Aplica recuperação e decisões do catálogo em importações transitórias de estoque."""
import re
from collections import defaultdict
from collections.abc import Sequence
from dataclasses import dataclass, replace
from decimal import Decimal
from heapq import nsmallest
from typing import Any

from app.config import Settings
from app.ingestion.stock_tables import TableRow
from app.matching.application_matcher import part_type
from app.matching.product_engine import COMMERCIAL, assess_product, vehicle_overlap
from app.matching.product_normalization import NormalizedProduct, applications_from_text, normalize_product
from app.matching.product_schemas import Decision, ProductInput
from app.matching.rule_matcher import DASHED_REFERENCE, matching_codes
from app.normalization.text_normalizer import fold, normalize
from app.normalization.unit_parser import PACKAGE, parse_unit

TECHNICAL_COLUMNS = ("material", "posicao", "lado", "dimensoes", "diametro", "tensao", "dentes")
FIELD_LABELS = {
    "unidade_padronizada": "Unidade", "embalagem": "Embalagem", "quantidade_por_embalagem": "Conteúdo da embalagem",
    "category": "Família da peça", "manufacturer": "Marca", "manufacturer_code": "Referência",
    "ean": "EAN/GTIN", "vehicle_compatibility": "Aplicação veicular", "vehicle_coverage": "Cobertura veicular",
    "posicao": "posição",
}
CONTENT = re.compile(r"[0-9]{1,10}(?:[.,][0-9]{1,6})?")
CABO_DE_VELA = re.compile(r"\bcabos?\s+(?:de\s+)?velas?\b")
EXPLICIT_YEARS = r"(?P<first>19[7-9][0-9]|20[0-9]{2})(?:\s*(?:[-/–—]|a|ate)\s*(?P<last>19[7-9][0-9]|20[0-9]{2}))?"
STATED_MODEL_YEARS = re.compile(rf"(?P<model>[a-z][a-z0-9]*(?: [a-z0-9]+){{1,3}}?) {EXPLICIT_YEARS}")
MAX_WEAK_POSTINGS = 250
MAX_STRONG_CANDIDATES = 200
Identity = tuple[str, str]


@dataclass(frozen=True)
class StockProfile:
    key: Identity
    source: str
    description: str | None
    application: str
    product: NormalizedProduct
    keys: dict[str, int]
    conflicts: tuple[str, ...]
    declared_presentation: bool
    family: str | None

    def technical_keys(self) -> list[str]:
        return [key for key in self.keys if key.startswith(("ean:", "ref:"))]

    def anchors(self) -> list[str]:
        return [f"sku:{self.key[0]}", *self.technical_keys()]

    def presentation(self) -> dict[str, str | None]:
        item = self.product.item
        amount = item.quantidade_por_embalagem
        return {
            "embalagem": item.embalagem,
            "quantidade_por_embalagem": format(amount.normalize(), "f") if amount is not None else None,
        }

    def presentation_evidence(self, role: str) -> str:
        item = self.presentation()
        normalized_unit = self.product.item.unidade_padronizada or "não identificada"
        return (f"{role} ({self.source}) — unidade informada {self.key[1]}, unidade normalizada {normalized_unit}, "
                f"embalagem {item['embalagem'] or 'não identificada'}, "
                f"conteúdo {item['quantidade_por_embalagem'] or 'não identificado'}.")


@dataclass(frozen=True)
class StockMatch:
    kind: str
    status: str
    score: float
    evidence: tuple[str, ...]
    blocks: tuple[str, ...]

    def block(self, reason: str) -> "StockMatch":
        return replace(self, status="bloqueado", blocks=(*self.blocks, reason))

    def view(self) -> dict[str, Any]:
        return {
            "tipo": self.kind, "status": self.status, "score": self.score,
            "evidencias": list(self.evidence), "bloqueios": list(self.blocks),
        }


def metadata(row: TableRow, column: str, *, text_only: bool = False) -> str | None:
    value = row.fields.get(column)
    if value is None or isinstance(value, str) and not value.strip():
        return None
    if (not isinstance(value, (str, int, float)) or isinstance(value, bool)
            or text_only and not isinstance(value, str)):
        raise ValueError(f"{row.source}: {column} deve conter texto ou valor no formato indicado.")
    return str(value).strip()


def valid_gtin(value: str) -> bool:
    if len(value) not in {8, 12, 13, 14} or not value.isascii() or not value.isdigit() or not int(value):
        return False
    total = sum(int(digit) * (3 if index % 2 == 0 else 1) for index, digit in enumerate(reversed(value[:-1])))
    return (-total) % 10 == int(value[-1])


def disjoint_stated_years(description: str, application: str) -> bool:
    """Compara anos fechados quando o mesmo fabricante e modelo aparecem nos dois textos."""
    declared = STATED_MODEL_YEARS.fullmatch(" ".join(fold(application).split()))
    if declared is None:
        return False
    model = re.escape(declared["model"])
    years_pattern = re.compile(
        rf"\b{model} {EXPLICIT_YEARS}\b(?!\s*(?:[-/–—+]|\ba(?:te)?\b|\bem diante\b))"
    )
    declared_first = int(declared["first"])
    declared_last = int(declared["last"] or declared["first"])
    mentioned = [
        (int(match["first"]), int(match["last"] or match["first"]))
        for match in years_pattern.finditer(" ".join(fold(description).split()))
    ]
    return bool(mentioned and declared_first <= declared_last and all(
        first <= last and (last < declared_first or first > declared_last)
        for first, last in mentioned
    ))


def stock_profile(row: TableRow, key: Identity, description: str | None, settings: Settings) -> StockProfile:
    sku, unit = key
    application = metadata(row, "aplicacao", text_only=True) or ""
    if len(application) > 1_000:
        raise ValueError(f"{row.source}: aplicação pode ter até 1000 caracteres.")
    package_text = metadata(row, "embalagem", text_only=True)
    contents = metadata(row, "quantidade_por_embalagem")
    declared = package_text is not None and contents is not None
    explicit_avulso = normalize(package_text or "") in {"unidade", "avulso"}
    package = "avulso" if explicit_avulso else package_text
    if contents and not CONTENT.fullmatch(contents):
        raise ValueError(f"{row.source}: quantidade_por_embalagem deve ser um número positivo.")
    count = Decimal(contents.replace(",", ".")) if contents else None
    if count == 1 and package is None and normalize(unit) == "unidade":
        package = "avulso"
    family = part_type(description or "")
    if not family and CABO_DE_VELA.search(normalize(description or "")):
        family = "Cabo de vela"
    category = metadata(row, "categoria", text_only=True) or family
    attributes = {column: value for column in TECHNICAL_COLUMNS if (value := metadata(row, column))}
    stated_applications = applications_from_text(application)
    try:
        product_input = ProductInput(
            supplier_id="arquivo", supplier_sku=sku[:100],
            description=description or f"SKU {sku}",
            manufacturer=metadata(row, "marca", text_only=True),
            manufacturer_code=metadata(row, "referencia", text_only=True),
            ean=metadata(row, "ean", text_only=True), category=category, unit=unit,
            packaging=package, units_per_package=count, technical_attributes=attributes,
            vehicle_compatibility=stated_applications,
        )
        product = normalize_product(product_input, settings.product_attribute_synonyms)
        inferred = (
            normalize_product(product_input.model_copy(update={"technical_attributes": {}, "vehicle_compatibility": []}))
            if description and (attributes or stated_applications) else None
        )
    except ValueError as exc:
        raise ValueError(f"{row.source}: dados técnicos inválidos. {exc}") from exc
    if product.item.ean_gtin and not valid_gtin(product.item.ean_gtin):
        raise ValueError(f"{row.source}: EAN/GTIN inválido. Confira os dígitos e preserve zeros à esquerda.")

    conflicts = []
    disjoint_applications = bool(
        inferred and stated_applications and inferred.vehicles and not vehicle_overlap(inferred.vehicles, product.vehicles)
    )
    if disjoint_applications or description and disjoint_stated_years(description, application):
        conflicts.append(f"A aplicação veicular da descrição diverge da coluna aplicacao em {row.source}.")
    if inferred:
        for value in product.attribute_normalization:
            identified = inferred.item.especificacoes.get(value.attribute)
            if identified is not None and identified != value.canonical:
                label = FIELD_LABELS.get(value.attribute, value.attribute)
                conflicts.append(
                    f"A descrição de {row.source} informa {label} {identified}, "
                    f"mas a coluna {value.source_field} informa {value.canonical}."
                )
    if explicit_avulso and count is not None and count != 1:
        conflicts.append(f"Embalagem avulsa em {row.source} exige conteúdo 1, mas a coluna informa {count:g}.")
    for label, text in (("unidade de venda", unit), ("descrição", description or "")):
        implied = PACKAGE.search(normalize(text))
        if implied and product.item.embalagem and implied[0] != product.item.embalagem:
            conflicts.append(f"Embalagem declarada diverge da {label} em {row.source}.")
    if package == "avulso" and product.item.embalagem != "avulso":
        conflicts.append(f"Embalagem avulsa declarada diverge da apresentação de {row.source}.")
    commercial = [
        ("descrição", parse_unit(description or "")),
        ("coluna embalagem", parse_unit("", packaging=package_text)),
        ("coluna quantidade_por_embalagem", parse_unit("", unit=unit, content=contents) if contents
         else (None, None, None)),
    ]
    known_contents = [(label, (base, amount)) for label, (base, _, amount) in commercial if amount is not None]
    if len({value for _, value in known_contents}) > 1:
        details = ", ".join(f"{label} informa {amount:g} {base}" for label, (base, amount) in known_contents)
        conflicts.append(f"Conteúdo da embalagem divergente em {row.source} — {details}.")
    keys = product.search_keys()
    if not description:
        keys = {term: weight for term, weight in keys.items() if not term.startswith("text:")}
    if reference := product.item.referencia:
        code = reference.replace("-", "") if DASHED_REFERENCE.fullmatch(reference) else reference
        keys[f"code:{code}"] = 8
    application = normalize(application)
    if application:
        keys[f"fit_text:{application}"] = 2
    return StockProfile(key, row.source, description, application, product, keys, tuple(conflicts), declared, family)


class StockMatchIndex:
    """Materializa chaves oficiais em memória e conserva todos os pares fortes."""

    def __init__(self, offers: Sequence[StockProfile]) -> None:
        self.terms = defaultdict(list)
        for index, offer in enumerate(offers):
            self.terms[f"sku:{offer.key[0]}"].append(index)
            for key in offer.keys:
                self.terms[key].append(index)

    def candidates(self, requested: StockProfile, limit: int) -> tuple[list[int], set[str], bool]:
        anchors = requested.anchors()
        strong = {
            index for term in anchors for index in self.terms.get(term, ())[:MAX_STRONG_CANDIDATES + 1]
        }
        if len(strong) > MAX_STRONG_CANDIDATES:
            return sorted(strong)[:limit], set(anchors), True
        scores: dict[int, int] = defaultdict(int)
        omitted_postings = False
        for term, weight in requested.keys.items():
            if term.startswith(("ean:", "ref:")):
                continue
            matches = self.terms.get(term, ())
            if len(matches) > MAX_WEAK_POSTINGS:
                omitted_postings = True
                continue
            for index in matches:
                scores[index] += weight
        weak = scores.keys() - strong
        selected = nsmallest(limit, weak, key=lambda index: (-scores[index], index))
        return sorted(strong) + selected, set(), omitted_postings or len(weak) > limit


def ambiguous_balances(
    offers: Sequence[StockProfile], suppliers: Sequence[str], sources: Sequence[str],
) -> dict[int, str]:
    """Segura aliases interligados de um mesmo fornecedor que podem descrever o mesmo saldo."""
    first: dict[tuple[str, str], int] = {}
    parents = list(range(len(offers)))

    def root(index: int) -> int:
        while parents[index] != index:
            parents[index] = parents[parents[index]]
            index = parents[index]
        return index

    for index, offer in enumerate(offers):
        for key in offer.anchors():
            previous = first.setdefault((suppliers[index], key), index)
            parents[root(index)] = root(previous)
    groups: dict[int, list[int]] = defaultdict(list)
    for index in range(len(offers)):
        groups[root(index)].append(index)
    blocked = {}
    for members in groups.values():
        if len(members) < 2:
            continue
        locations = " · ".join(sources[index] for index in members[:3])
        if len(members) > 3:
            locations += f" e outros {len(members) - 3} registros"
        reason = f"Ofertas do mesmo fornecedor podem compartilhar o saldo. Confira os registros: {locations}."
        for index in members:
            blocked[index] = reason
    return blocked


def assess_stock(
    requested: StockProfile, offered: StockProfile, settings: Settings, stock_skus: set[str],
) -> StockMatch | None:
    assessment = assess_product(requested.product, offered.product, settings.product_match_policy)
    left, right = requested.product.item, offered.product.item
    signals = assessment.matching_evidence
    same_application = bool(
        signals["vehicle_overlap"] or requested.application and requested.application == offered.application
    )
    shared_code = bool(left.referencia and right.referencia and matching_codes(left.referencia, right.referencia))
    conflicting_family = requested.family and offered.family and requested.family != offered.family
    if not (
        requested.key[0] == offered.key[0] or signals["same_ean"] or shared_code or same_application
        or not conflicting_family and offered.description and signals["lexical_similarity"] * 100 >= settings.cutoff
    ):
        return None
    exact = requested.key == offered.key
    kind = ("sku_exato" if exact else "ean" if signals["same_ean"] else
            "marca_referencia" if signals["same_manufacturer_code"] else "candidato")
    evidence = []
    if exact:
        evidence.append(f"SKU interno {requested.key[0]} e unidade {requested.key[1]} coincidem nos arquivos.")
    if signals["same_ean"]:
        evidence.append(f"EAN/GTIN compartilhado {left.ean_gtin}.")
    if signals["same_manufacturer_code"]:
        evidence.append(f"Mesmo fabricante e referência {left.marca} {left.referencia}.")
    elif shared_code:
        evidence.append(f"Referência compartilhada {left.referencia}.")
    if same_application:
        evidence.append("Aplicação em comum identificada.")
    if not evidence and signals["lexical_similarity"]:
        evidence.append(f"Similaridade textual de {round(100 * signals['lexical_similarity'])}%.")
    evidence.extend([requested.presentation_evidence("Estoque"), offered.presentation_evidence("Oferta")])

    blocks = list(dict.fromkeys([*requested.conflicts, *offered.conflicts, *(
        f"{FIELD_LABELS.get(conflict['field'], conflict['field'].replace('_', ' ').capitalize())} divergente."
        for conflict in assessment.conflicts
    )]))
    if requested.key[1] != offered.key[1]:
        blocks.append(f"Unidade de venda diferente da solicitada ({requested.key[1]} × {offered.key[1]}).")
    if offered.key[0] != requested.key[0] and offered.key[0] in stock_skus:
        blocks.append("O SKU da oferta já pertence a outro item no arquivo de estoque.")
    for field in ("marca", "ean_gtin"):
        value_a, value_b = getattr(left, field), getattr(right, field)
        if value_a and value_b and value_a != value_b:
            blocks.append(f"{'Marca' if field == 'marca' else 'EAN/GTIN'} divergente.")
    if left.referencia and right.referencia and not shared_code:
        blocks.append("Referência divergente.")
    if conflicting_family:
        blocks.append("Família da peça divergente.")
    if requested.application and offered.application and requested.application != offered.application and not (
        requested.product.vehicles and offered.product.vehicles
    ):
        blocks.append("Aplicações declaradas divergentes.")
    if blocks:
        return StockMatch(kind, "bloqueado", assessment.confidence_score, tuple(evidence), tuple(dict.fromkeys(blocks)))

    if any(getattr(item, field) is None for item in (left, right) for field in COMMERCIAL):
        blocks.append("Confirme a apresentação comercial e o conteúdo da embalagem.")
    elif not exact and not (requested.declared_presentation and offered.declared_presentation):
        blocks.append("Confirme a embalagem e o conteúdo declarados para os dois SKUs.")
    if requested.application and not (offered.application or offered.product.vehicles):
        blocks.append("Confirme a aplicação solicitada na oferta.")
    partial = [field for field in signals["missing_or_partial"] if field not in COMMERCIAL]
    if partial and (offered.description or right.especificacoes or offered.product.vehicles):
        fields = ", ".join(FIELD_LABELS.get(field, field.replace("_", " ")) for field in dict.fromkeys(partial))
        blocks.append(f"Confirme os atributos técnicos com evidência parcial: {fields}.")
    if offered.description and signals["lexical_similarity"] * 100 < settings.cutoff:
        blocks.append("Confira as descrições divergentes.")
    if not exact and not signals["same_ean"] and not signals["same_manufacturer_code"]:
        blocks.insert(0, "Confirme a identidade por SKU, EAN ou fabricante e referência.")
    elif not exact and assessment.decision != Decision.AUTO_APPROVED:
        blocks.append("O motor exige conferência das evidências técnicas ou comerciais.")
    return StockMatch(kind, "revisao" if blocks else "automatico", assessment.confidence_score,
                      tuple(evidence), tuple(blocks))
