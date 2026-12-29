"""Normalização de produtos registrados e seus índices de recuperação."""
import re
from dataclasses import dataclass

from app.matching.application_matcher import fitments
from app.matching.product_schemas import ProductInput, VehicleApplication
from app.matching.rule_matcher import DASHED_REFERENCE
from app.models.schemas import ItemData, RawItem
from app.normalization.attribute_extractor import extract_attributes
from app.normalization.structured_attributes import (
    DEFAULT_ATTRIBUTE_SYNONYMS, AttributeNormalization, normalize_synonym_config,
)
from app.normalization.text_normalizer import identity, normalize

ALIASES = {
    "material": "material", "lado": "lado", "side": "lado", "position": "lado", "posicao": "lado",
    "dimensions": "dimensoes", "dimensoes": "dimensoes", "diameter": "diametro",
    "voltage": "tensao", "teeth": "dentes", "tooth count": "dentes", "numero de dentes": "dentes", "bearing": "rolamento",
    "thickness": "espessura", "minimum thickness": "espessura minima",
}
ABBREVIATIONS = {
    "ret": "retentor", "veloc": "velocimetro", "rol": "rolamento", "ign": "ignicao",
    "dt": "dianteiro", "tras": "traseiro",
}
STOP_WORDS = {"do", "da", "dos", "das", "com", "sem", "para", "unidade"}
POSITIONS = {
    "dianteira": "dianteiro", "traseira": "traseiro", "esquerda": "esquerdo", "direita": "direito",
    "front": "dianteiro", "rear": "traseiro", "left": "esquerdo", "right": "direito",
}


def vehicle_model(text: str) -> str:
    return re.sub(r"(?<=[a-z])(?=[0-9])|(?<=[0-9])(?=[a-z])", " ", normalize(text))


def applications_from_text(text: str) -> list[VehicleApplication]:
    return [
        VehicleApplication(make=vehicle.vehicle.split(" ", 1)[0], model=vehicle.vehicle.split(" ", 1)[1],
                           year_from=vehicle.start, year_to=vehicle.end, version=" ".join(vehicle.versions) or None)
        for vehicle in fitments(text)
    ]


def reference_pair(manufacturer: str, code: str) -> tuple[str, str]:
    maker = identity(manufacturer) or ""
    reference = identity(code) or ""
    if not maker or not reference or any(ord(char) < 32 for char in maker + reference):
        raise ValueError("Fabricante e referência devem conter identificadores válidos.")
    return maker, reference


@dataclass(frozen=True)
class NormalizedProduct:
    item: ItemData
    vehicles: tuple[VehicleApplication, ...]
    codes: frozenset[tuple[str, str]]
    cross_references: frozenset[tuple[str, str]]
    attribute_normalization: tuple[AttributeNormalization, ...] = ()

    def search_keys(self) -> dict[str, int]:
        tokens = {
            token for token in self.item.descricao_normalizada.split()
            if len(token) >= 3 and token not in STOP_WORDS
        }
        keys = {f"text:{token[:100]}": 1 for token in sorted(tokens, key=lambda token: (-len(token), token))[:24]}
        if self.item.ean_gtin:
            keys[f"ean:{self.item.ean_gtin}"] = 60
        if self.item.categoria:
            keys[f"category:{self.item.categoria[:240]}"] = 1
        for maker, code in self.codes | self.cross_references:
            compact = code.replace("-", "") if DASHED_REFERENCE.fullmatch(code) else code
            keys[f"ref:{maker[:240]}\x1f{compact[:100]}"] = 45
        for vehicle in self.vehicles:
            keys[f"fit:{vehicle.make[:80]}\x1f{vehicle.model[:160]}"] = 2
        return keys


def normalize_product(product: ProductInput, synonyms: dict[str, dict[str, str]] | None = None) -> NormalizedProduct:
    dictionary = normalize_synonym_config(synonyms or {})
    avulso = normalize(product.packaging or "") == "avulso"
    raw = RawItem(
        descricao=product.description, codigo=product.supplier_sku, marca=product.manufacturer,
        referencia=product.manufacturer_code, ean=product.ean, categoria=product.category,
        unidade=product.unit, embalagem="unidade" if avulso else product.packaging,
        conteudo=format(product.units_per_package, "f") if product.units_per_package is not None else None,
        page=1, row=1,
    )
    item = extract_attributes(raw)
    if avulso and item.embalagem is None:
        item.embalagem = "avulso"
    item.descricao_normalizada = " ".join(ABBREVIATIONS.get(token, token)
                                         for token in item.descricao_normalizada.split())
    if not item.descricao_normalizada:
        raise ValueError("Descrição sem termos pesquisáveis.")
    item.especificacoes.pop("lado", None)
    tokens = {POSITIONS.get(token, token) for token in item.descricao_normalizada.split()}
    for field, options in (("posicao", {"dianteiro", "traseiro"}), ("lado", {"esquerdo", "direito"})):
        if positions := options & tokens:
            item.especificacoes[field] = "/".join(sorted(positions))
    if teeth := re.search(r"\b(\d{2,3})\s*(?:dentes|d)\b", item.descricao_normalizada):
        item.especificacoes["dentes"] = teeth[1]
    attribute_normalization: list[AttributeNormalization] = []
    explicit_values: dict[str, str] = {}
    for name, value in product.technical_attributes.items():
        key = normalize(name)
        attribute = ALIASES.get(key, key.replace(" ", "_"))
        explicit = normalize(str(value))
        if not attribute or not explicit:
            raise ValueError("Atributo técnico sem nome ou valor pesquisável.")
        if attribute in {"dimensoes", "rolamento"}:
            explicit = explicit.replace(" ", "")
        if attribute == "dentes":
            explicit = explicit.removesuffix(" dentes")
        if attribute == "lado":
            explicit = POSITIONS.get(explicit, explicit)
            if explicit in {"dianteiro", "traseiro"}:
                attribute = "posicao"
        canonical = dictionary.get(attribute, {}).get(explicit, explicit)
        rule = "format"
        if canonical != explicit:
            rule = ("default_synonym" if explicit in DEFAULT_ATTRIBUTE_SYNONYMS.get(attribute, {})
                    else "configured_synonym")
        if explicit_values.setdefault(attribute, canonical) != canonical:
            raise ValueError(f"Valores estruturados conflitantes para {attribute}.")
        attribute_normalization.append(AttributeNormalization(name, attribute, value, canonical, rule=rule))
    item.especificacoes.update(explicit_values)
    codes = frozenset(reference_pair(item.marca, value)
                      for value in [item.referencia, *product.alternate_codes] if item.marca and value)
    crosses = frozenset(reference_pair(row.manufacturer, row.code) for row in product.cross_references)
    applications = product.vehicle_compatibility or applications_from_text(product.description)
    vehicles = tuple(row.model_copy(update={
        "make": normalize(row.make), "model": vehicle_model(row.model), "version": normalize(row.version) if row.version else None,
    }) for row in applications)
    return NormalizedProduct(item, vehicles, codes, crosses, tuple(attribute_normalization))
