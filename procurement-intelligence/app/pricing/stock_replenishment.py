"""Gera uma PR de estoque e distribui as quantidades pelo menor custo unitário."""
import re
from collections import defaultdict
from collections.abc import Sequence
from dataclasses import dataclass
from hashlib import sha256
from typing import Any

from app.config import Settings
from app.ingestion.stock_tables import TableRow, file_origin, read_table
from app.normalization.text_normalizer import fold
from app.pricing.stock_matching import (
    StockMatch, StockMatchIndex, StockProfile, ambiguous_balances, assess_stock, metadata, stock_profile,
)

STOCK_COLUMNS = {"sku", "unidade", "descricao", "estoque_atual", "estoque_alvo"}
QUOTE_COLUMNS = {"sku", "unidade", "preco_unitario", "estoque_disponivel"}
COUNT = re.compile(r"[0-9]{1,12}")
PRICE = re.compile(r"([0-9]{1,12})(?:[.,]([0-9]{1,2}))?")
MAX_ASSESSMENTS = 100_000
Identity = tuple[str, str]


@dataclass(frozen=True)
class RequisitionLine:
    key: Identity
    description: str
    on_hand: int
    target: int
    reference_cents: int | None
    filename: str
    line: int
    worksheet: str | None
    profile: StockProfile

    @property
    def quantity(self) -> int:
        return max(self.target - self.on_hand, 0)

    def view(self, *, limited: bool) -> dict[str, Any]:
        sku, unit = self.key
        return {
            "sku": sku, "unidade": unit, "descricao": self.description, "estoque_atual": self.on_hand,
            "estoque_alvo": self.target, "quantidade": self.quantity, "custo_referencia": money(self.reference_cents),
            "busca_limitada": limited,
            "marca": self.profile.product.item.marca, "referencia": self.profile.product.item.referencia,
            "ean": self.profile.product.item.ean_gtin, "aplicacao": self.profile.application or None,
            **self.profile.presentation(),
            **file_origin(self.filename, self.line, self.worksheet),
        }


@dataclass(frozen=True)
class SupplierUpload:
    supplier: str
    filename: str
    contents: bytes


@dataclass(frozen=True)
class SupplierOffer:
    supplier: str
    price_cents: int
    available: int
    filename: str
    line: int
    worksheet: str | None
    profile: StockProfile

    def candidate(self, match: StockMatch) -> dict[str, Any]:
        sku, unit = self.profile.key
        return {
            "fornecedor": self.supplier, "sku": sku, "unidade": unit, "descricao": self.profile.description,
            "preco_unitario": money(self.price_cents), "estoque_disponivel": self.available,
            "matching": match.view(), **file_origin(self.filename, self.line, self.worksheet),
        }


def required_text(row: TableRow, column: str, max_length: int) -> str:
    value = row.fields.get(column)
    if not isinstance(value, str) or not value.strip() or len(value.strip()) > max_length:
        raise ValueError(f"{row.source}: {column} deve ser texto preenchido com até {max_length} caracteres.")
    return value.strip()


def row_identity(row: TableRow) -> Identity:
    return required_text(row, "sku", 120), required_text(row, "unidade", 40)


def quantity(row: TableRow, column: str) -> int:
    raw = row.fields.get(column)
    if isinstance(raw, float) and raw.is_integer():
        raw = int(raw)
    value = str(raw).strip()
    if not COUNT.fullmatch(value):
        raise ValueError(f"{row.source}: {column} deve ser uma quantidade inteira não negativa de até 12 dígitos.")
    return int(value)


def price(row: TableRow, column: str, *, optional: bool = False) -> int | None:
    raw = row.fields.get(column)
    if optional and (raw is None or not str(raw).strip()):
        return None
    value = str(raw).strip().removeprefix("R$").strip()
    parsed = PRICE.fullmatch(value)
    if parsed is None:
        raise ValueError(f"{row.source}: {column} deve ser um valor em reais com até duas casas decimais.")
    cents = int(parsed[1]) * 100 + int((parsed[2] or "").ljust(2, "0"))
    if cents <= 0:
        raise ValueError(f"{row.source}: {column} deve ser maior que zero.")
    return cents


def money(cents: int | None) -> str | None:
    if cents is None:
        return None
    whole, fraction = divmod(abs(cents), 100)
    return f"{'-' if cents < 0 else ''}{whole}.{fraction:02d}"


def load_inventory(filename: str, contents: bytes, settings: Settings) -> list[RequisitionLine]:
    seen = set()
    inventory = []
    for row in read_table(filename, contents, STOCK_COLUMNS):
        key = row_identity(row)
        if key in seen:
            raise ValueError(f"{row.source}: SKU {key[0]} e unidade {key[1]} repetidos no estoque.")
        seen.add(key)
        description = required_text(row, "descricao", 1_000)
        inventory.append(RequisitionLine(
            key, description, quantity(row, "estoque_atual"),
            quantity(row, "estoque_alvo"), price(row, "custo_referencia", optional=True),
            row.filename, row.line, row.worksheet, stock_profile(row, key, description, settings),
        ))
    if not seen:
        raise ValueError(f"{filename}: o arquivo de estoque precisa conter pelo menos um item.")
    return inventory


def load_offers(uploads: Sequence[SupplierUpload], settings: Settings) -> list[SupplierOffer]:
    offers = []
    names = {}
    seen_files = set()
    seen_keys = set()
    for upload in uploads:
        supplier_key = fold(" ".join(upload.supplier.split()))
        name = names.setdefault(supplier_key, upload.supplier)
        file_key = supplier_key, sha256(upload.contents).digest()
        if file_key in seen_files:
            raise ValueError(f"{upload.filename}: este arquivo de cotação já foi informado para {name}.")
        seen_files.add(file_key)
        for row in read_table(upload.filename, upload.contents, QUOTE_COLUMNS):
            key = row_identity(row)
            if (supplier_key, key) in seen_keys:
                raise ValueError(f"{row.source}: {name} tem mais de uma oferta para SKU {key[0]} e unidade {key[1]}.")
            seen_keys.add((supplier_key, key))
            price_cents = price(row, "preco_unitario")
            assert price_cents is not None
            description = metadata(row, "descricao", text_only=True)
            offers.append(SupplierOffer(
                name, price_cents, quantity(row, "estoque_disponivel"), row.filename, row.line, row.worksheet,
                stock_profile(row, key, description, settings),
            ))
    return offers


def match_offers(
    requisition: Sequence[RequisitionLine], offers: Sequence[SupplierOffer], stock_skus: set[str], settings: Settings,
) -> tuple[list[dict[int, StockMatch]], set[int]]:
    profiles = [offer.profile for offer in offers]
    index = StockMatchIndex(profiles)
    stock_blocks = ambiguous_balances(
        profiles, [offer.supplier for offer in offers],
        [f"{file_origin(offer.filename, offer.line, offer.worksheet)['arquivo']}, linha {offer.line}" for offer in offers],
    )
    windows, crowded, limited = [], set(), set()
    count = 0
    for line_index, line in enumerate(requisition):
        candidates, overflow, incomplete = index.candidates(line.profile, min(settings.top_n, 50))
        count += len(candidates)
        if count > MAX_ASSESSMENTS:
            raise ValueError("A análise excede 100 mil pares de candidatos. Divida a importação em lotes menores.")
        windows.append(candidates)
        crowded.update(overflow)
        if incomplete:
            limited.add(line_index)
    results = []
    assignments: dict[int, list[dict[int, StockMatch]]] = defaultdict(list)
    for line, candidates in zip(requisition, windows, strict=True):
        matches = {}
        for candidate in candidates:
            offer = offers[candidate]
            match = assess_stock(line.profile, offer.profile, settings, stock_skus)
            if match is None:
                continue
            if candidate in stock_blocks:
                match = match.block(stock_blocks[candidate])
            if crowded.intersection(offer.profile.anchors()):
                match = match.block("Há muitas ofertas com o mesmo identificador. Confirme o SKU e o saldo.")
            if not offer.available:
                match = match.block("Fornecedor informou saldo zero.")
            matches[candidate] = match
            if match.status == "automatico":
                assignments[candidate].append(matches)
        results.append(matches)
    for candidate, lines in assignments.items():
        if len(lines) > 1:
            for matches in lines:
                matches[candidate] = matches[candidate].block("A mesma oferta atende mais de uma linha da PR.")
    return results, limited


def optimize_stock(
    stock_filename: str, stock_contents: bytes, supplier_uploads: Sequence[SupplierUpload], settings: Settings,
) -> dict[str, Any]:
    inventory = load_inventory(stock_filename, stock_contents, settings)
    requisition = [line for line in inventory if line.quantity]
    offers = load_offers(supplier_uploads, settings)
    candidate_groups, limited = match_offers(requisition, offers, {line.key[0] for line in inventory}, settings)
    balances = [offer.available for offer in offers]
    orders: dict[str, list[dict[str, Any]]] = defaultdict(list)
    totals: dict[str, int] = defaultdict(int)
    pending = []
    reviews = []
    covered = comparable = planned_cents = reference_cents = comparable_cents = 0

    for line_index, (line, matches) in enumerate(zip(requisition, candidate_groups, strict=True)):
        sku, unit = line.key
        remaining = line.quantity
        line_cents = 0
        ranked = sorted(
            (index for index, match in matches.items() if match.status == "automatico"),
            key=lambda index: (offers[index].price_cents, offers[index].supplier.casefold()),
        )
        request_item = {"sku": sku, "unidade": unit, "descricao": line.description}
        excluded = [offers[index].candidate(match) for index, match in matches.items() if match.status != "automatico"]
        if excluded:
            reviews.append({**request_item, "candidatos": excluded})
        for index in ranked:
            offer = offers[index]
            amount = min(remaining, balances[index])
            if not amount:
                continue
            remaining -= amount
            balances[index] -= amount
            subtotal = amount * offer.price_cents
            totals[offer.supplier] += subtotal
            line_cents += subtotal
            orders[offer.supplier].append({
                **request_item, "sku_fornecedor": offer.profile.key[0], "quantidade": amount,
                "preco_unitario": money(offer.price_cents), "subtotal": money(subtotal),
                "matching": matches[index].view(),
                **file_origin(offer.filename, offer.line, offer.worksheet),
            })
            if not remaining:
                break
        planned_cents += line_cents
        if not remaining:
            covered += 1
            if line.reference_cents is not None:
                comparable += 1
                reference_cents += line.reference_cents * line.quantity
                comparable_cents += line_cents
            continue
        if ranked:
            reason = "Saldo informado pelos fornecedores insuficiente."
        elif any(offers[index].profile.key[0] == sku and offers[index].profile.key[1] != unit for index in matches):
            reason = "O SKU foi cotado em outra unidade."
        elif matches:
            reason = "Há candidatos que precisam de conferência antes da compra."
        elif line_index in limited:
            reason = "A busca foi limitada e não encontrou oferta elegível no recorte analisado."
        elif not supplier_uploads:
            reason = "Cotações ainda não informadas."
        else:
            reason = "Nenhuma cotação para este SKU e unidade."
        pending.append({
            **request_item, "quantidade_pendente": remaining, "motivo": reason,
            "candidatos": [offers[index].candidate(match) for index, match in matches.items()],
        })

    warnings = ["Listas em BRL, calculadas pelo preço unitário e o saldo informado em cada oferta."]
    if limited:
        sample = ", ".join(f"{requisition[index].key[0]} ({requisition[index].key[1]})" for index in sorted(limited)[:10])
        if len(limited) > 10:
            sample += f" e outros {len(limited) - 10} marcados na PR"
        warnings.append(
            f"A busca de candidatos foi limitada para {sample}. "
            "Termos muito frequentes ou candidatos excedentes ficaram fora da análise."
        )
    if covered > comparable:
        warnings.append(f"Itens cobertos sem custo de referência: {covered - comparable}.")
    return {
        "pr": {"itens": [line.view(limited=index in limited) for index, line in enumerate(requisition)]},
        "pedidos": [
            {"fornecedor": name, "subtotal": money(totals[name]), "itens": items}
            for name, items in sorted(orders.items(), key=lambda entry: entry[0].casefold())
        ],
        "pendencias": pending,
        "revisoes": reviews,
        "resumo": {
            "itens_pr": len(requisition), "itens_cobertos": covered, "itens_comparaveis": comparable,
            "custo_planejado": money(planned_cents),
            "custo_cesta_comparavel": money(comparable_cents) if comparable else None,
            "referencia_cesta_comparavel": money(reference_cents) if comparable else None,
            "economia": money(reference_cents - comparable_cents) if comparable else None,
        },
        "avisos": warnings,
    }
