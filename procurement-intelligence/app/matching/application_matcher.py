"""Sugestões por aplicação com evidência explícita de peça, veículo e anos."""
import re
from collections import defaultdict
from dataclasses import dataclass
from itertools import combinations
from typing import Any

from app.normalization.text_normalizer import fold, normalize

PARTS = {
    "Cabo de velocímetro": r"\bcabo\s+(?:d[eo]\s+)?veloc(?:imetro)?\b",
    "Cabo de embreagem": r"\bcabo\s+(?:d[eo]\s+)?embreagem\b",
    "Cabo de acelerador": r"\bcabo\s+(?:d[eo]\s+)?acelerador\b",
    "Jogo de juntas": r"\bjogo\s+(?:d[eo]\s+)?juntas?\b",
    "Junta de cabeçote": r"\bjunta\s+(?:d[eo]\s+)?cabecote\b",
    "Junta da tampa de válvula": r"\b(?:junta|guarnicao)\s+(?:da\s+)?tampa\s+(?:d[ea]\s+)?valvula\b",
    "Retentor do pinhão": r"\bretentor\s+(?:d[eo]\s+)?pinhao\b",
    "Retentor de bengala": r"\bretentor\b.{0,24}\bbengala\b",
    "Patim de freio": r"\bpatim\s+(?:d[eo]\s+)?freio\b",
    "Pastilha de freio": r"\bpastilha\s+(?:d[eo]\s+)?freio\b",
}
VEHICLES = {
    "honda": ("nxr", "cg", "xre", "crf", "cbr", "cbx", "cb", "biz", "pop", "nx", "xlr", "xr"),
    "yamaha": ("xtz", "ybr", "factor", "fazer", "lander", "tenere", "neo", "mt"),
    "suzuki": ("yes", "intruder", "burgman", "gs"),
    "dafra": ("speed", "kansas", "apache", "next", "citycom", "horizon"),
}
MAKES = "|".join(VEHICLES)
FAMILIES = "|".join(sorted({family for group in VEHICLES.values() for family in group}, key=lambda value: (-len(value), value)))
VEHICLE = re.compile(rf"\b(?:({MAKES})[\s/]+)?({FAMILIES})[\s-]*(\d{{2,4}})(i)?\b")
YEARS = re.compile(r"(?<!\d)(\d{4}|\d{2})\s*[-/–—]\s*(\d{4}|\d{2})(?!\d)")
VERSIONS = re.compile(r"\b(esdd|esd|es|ks|abs|cbs|cargo|fan|titan|start|mix|flex|injetada|carburada)\b")
BASE_NAMES = {"nxr": " Bros"}


@dataclass(frozen=True)
class Fitment:
    vehicle: str
    start: int
    end: int
    versions: tuple[str, ...]


def full_year(value: str) -> int:
    """Expande anos abreviados presentes nas aplicações dos catálogos."""
    year = int(value)
    if len(value) == 4:
        return year
    return (1900 if year >= 70 else 2000) + year


def fitments(application: str | None) -> list[Fitment]:
    """Extrai aplicações com modelo completo e intervalo fechado explícito."""
    text = fold(application or "")
    matches = list(VEHICLE.finditer(text))
    output = []
    inherited_make = None
    for index, vehicle in enumerate(matches):
        explicit_make, family, engine, injection_suffix = vehicle.groups()
        make = explicit_make or inherited_make
        inherited_make = None
        if not make or family not in VEHICLES[make]:
            continue
        stop = matches[index + 1].start() if index + 1 < len(matches) else len(text)
        segment = text[vehicle.end():stop]
        ranges = list(YEARS.finditer(segment))
        if len(ranges) != 1:
            continue
        start, end = map(full_year, ranges[0].groups())
        if not 1970 <= start <= end <= 2099:
            continue
        if re.fullmatch(r"[\s,;/|.]*", segment[ranges[0].end():]):
            inherited_make = make
        versions = set(VERSIONS.findall(segment))
        if injection_suffix:
            versions.add(injection_suffix)
        if segment.startswith("+"):
            versions.add("+")
        model = f"{make.title()} {family.upper()} {engine}{BASE_NAMES.get(family, '')}"
        output.append(Fitment(model, start, end, tuple(sorted(versions))))
    return output


def part_type(description: str) -> str | None:
    """Seleciona uma família de peça explicitamente descrita."""
    text = normalize(description)
    return next((name for name, pattern in PARTS.items() if re.search(pattern, text)), None)


def explicit_difference(a: dict[str, Any], b: dict[str, Any], keys: tuple[str, ...]) -> bool:
    """Detecta divergência somente quando os dois lados informam o campo."""
    return any(a.get(key) is not None and b.get(key) is not None and a[key] != b[key] for key in keys)


def application_alternatives(offers: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Propõe ofertas de fornecedores distintos para confirmação de aplicação."""
    groups: dict[tuple[str, str], list[tuple[dict[str, Any], Fitment]]] = defaultdict(list)
    for offer in offers:
        part = part_type(offer["descricao_original"])
        if part and offer["fornecedor_id"]:
            for vehicle in fitments(offer["aplicacao"]):
                groups[part, vehicle.vehicle].append((offer, vehicle))
    output = []
    seen: set[tuple[object, ...]] = set()
    for (part, model), members in groups.items():
        for (a, fit_a), (b, fit_b) in combinations(members, 2):
            if a["fornecedor_id"] == b["fornecedor_id"]:
                continue
            if a["item_canonico"] and a["item_canonico"] == b["item_canonico"]:
                continue
            if a["marca"] and a["marca"] == b["marca"] and a["referencia"] and a["referencia"] == b["referencia"]:
                continue
            if explicit_difference(a["especificacoes"], b["especificacoes"],
                                   ("lado", "dimensao", "dimensoes", "diametro", "tensao")):
                continue
            begin, end = max(fit_a.start, fit_b.start), min(fit_a.end, fit_b.end)
            if begin > end or (fit_a.versions and fit_b.versions and fit_a.versions != fit_b.versions):
                continue
            key = (a["item_id"], b["item_id"], model, begin, end, fit_a.versions, fit_b.versions)
            if key in seen:
                continue
            seen.add(key)
            notes = []
            if (fit_a.start, fit_a.end) != (fit_b.start, fit_b.end):
                notes.append("As faixas de anos são diferentes. Considere apenas a faixa em comum.")
            if not fit_a.versions and not fit_b.versions:
                notes.append("Confirme a versão da moto nas duas ofertas.")
            elif fit_a.versions != fit_b.versions:
                notes.append("Uma oferta deixa a versão em aberto. Confirme a variante exata com o fornecedor.")
            if explicit_difference(a, b, ("unidade", "embalagem", "quantidade")):
                notes.append("A apresentação difere. Confirme a embalagem antes de comparar os preços.")
            output.append({
                "tipo_peca": part, "veiculo": model, "ano_inicio": begin, "ano_fim": end,
                "oferta_a_id": a["item_id"], "oferta_b_id": b["item_id"],
                "versoes_a": fit_a.versions, "versoes_b": fit_b.versions, "observacoes": notes,
            })
    return sorted(output, key=lambda pair: (
        len(pair["observacoes"]), pair["tipo_peca"], pair["veiculo"], pair["ano_inicio"], pair["ano_fim"],
        pair["oferta_a_id"], pair["oferta_b_id"]))

