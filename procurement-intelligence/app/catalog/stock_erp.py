"""Projeção somente leitura das recomendações do Estoque Operator."""
import csv
import io
import json
import re
import shlex
from collections import Counter
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from decimal import Decimal, InvalidOperation
from pathlib import Path
from uuid import UUID

import httpx

from app.ingestion.stock_tables import MAX_ROWS, read_table
from app.normalization.text_normalizer import normalize

SOURCE_VARIABLE = re.compile(r"^\s*(?:export\s+)?(NEXT_PUBLIC_SUPABASE_URL|SUPABASE_SERVICE_ROLE_KEY)\s*=(.*)$")
SUPABASE_URL = re.compile(r"https://[a-z0-9-]+\.supabase\.co")
CONTENT_RANGE = re.compile(r"(?:[0-9]+-[0-9]+|\*)/([0-9]+)")
CANONICAL_UNITS = {
    "unidade": "UN", "caixa": "CX", "saco": "SC", "pacote": "PCT", "fardo": "FARDO",
    "rolo": "RL", "lata": "LATA", "frasco": "FRASCO", "kit": "KIT", "jogo": "JG",
    "par": "PR", "balde": "BALDE", "cartela": "CARTELA", "tambor": "TAMBOR", "blister": "BLISTER",
    "quilograma": "KG", "grama": "G", "litro": "L", "mililitro": "ML", "metro": "M",
    "centimetro": "CM", "milimetro": "MM", "polegada": "POL",
}
TAGPLUS_CODE_FIELDS = ("tagplus_code", "tagplus_code_alt", "tagplus_code_internal")
PAGE_SIZE = 500
STOCK_VIEW_PAGE_SIZE = 50
MAX_STOCK_VIEW_PAGE = 1_000
MAX_QUANTITY = 999_999_999_999
CENT = Decimal("0.01")
STALE_AFTER = timedelta(hours=48)
FIELDS = (
    "sku", "unidade", "descricao", "estoque_atual", "estoque_alvo", "custo_referencia",
    "erp_external_id", "erp_provider", "calculado_em", "sincronizado_em",
)
RECOMMENDATION_FIELDS = (
    "id,store_id,provider,product_id,external_id,description,current_stock,suggested_quantity,calculated_at,"
    "erp_products(id,store_id,provider,external_id,cost_price,synced_at,"
    "cci_unit:raw_data->UN,tagplus_unit:raw_data->unidade,"
    "tagplus_code:raw_data->codigo,tagplus_code_alt:raw_data->code,tagplus_code_internal:raw_data->codigo_interno)"
)
STOCK_CATALOG_FIELDS = (
    "id,store_id,provider,external_id,description,stock,synced_at,"
    "cci_unit:raw_data->UN,tagplus_unit:raw_data->unidade,"
    "tagplus_code:raw_data->codigo,tagplus_code_alt:raw_data->code,tagplus_code_internal:raw_data->codigo_interno"
)


@dataclass(frozen=True)
class ERPStore:
    alias: str
    name: str
    provider: str
    source_aliases: tuple[str, ...] = ()


STORES = {
    store.alias: store for store in (
        ERPStore("rr-motos", "R&R Motos", "cci", ("Loja CCI",)),
        ERPStore("rr-autopecas", "R&R Autopeças", "tagplus"),
    )
}


class ERPUnavailable(Exception):
    pass


def source_env_values(path: Path | None, variables: re.Pattern[str]) -> dict[str, str]:
    values = {}
    try:
        if path is not None:
            for line in path.read_text(encoding="utf-8-sig").splitlines():
                if match := variables.fullmatch(line):
                    name, value = match.groups()
                    tokens = shlex.split(value, comments=True)
                    if len(tokens) != 1 or name in values:
                        raise ValueError
                    values[name] = tokens[0]
    except (OSError, ValueError):
        raise ERPUnavailable("Confira o arquivo de configuração do Estoque Operator no servidor.") from None
    return values


def source_credentials(path: Path | None) -> tuple[str, str]:
    values = source_env_values(path, SOURCE_VARIABLE)
    url = values.get("NEXT_PUBLIC_SUPABASE_URL", "").rstrip("/")
    key = values.get("SUPABASE_SERVICE_ROLE_KEY", "")
    if not SUPABASE_URL.fullmatch(url) or not re.fullmatch(r"[A-Za-z0-9_.-]+", key):
        raise ERPUnavailable("Configure o acesso ao Estoque Operator no servidor.")
    return url, key


def source_client(path: Path | None) -> httpx.Client:
    url, key = source_credentials(path)
    headers = {"apikey": key, "Accept": "application/json"}
    if not key.startswith("sb_secret_"):
        headers["Authorization"] = f"Bearer {key}"
    return httpx.Client(base_url=f"{url}/rest/v1/", headers=headers, timeout=12, trust_env=False)


def read_rows(
    client: httpx.Client, table: str, params: dict[str, str | int], *, count: bool = False,
) -> tuple[list[dict], int | None]:
    try:
        response = client.get(table, params=params, headers={"Prefer": "count=exact"} if count else None)
        response.raise_for_status()
        payload = json.loads(response.content, parse_float=Decimal)
    except (httpx.HTTPError, ValueError):
        raise ERPUnavailable("O catálogo sincronizado não respondeu à leitura.") from None
    if not isinstance(payload, list) or any(not isinstance(row, dict) for row in payload):
        raise ERPUnavailable("O catálogo sincronizado retornou um formato inesperado.")
    total = None
    if count:
        matched = CONTENT_RANGE.fullmatch(response.headers.get("Content-Range", ""))
        if not matched or len(matched[1]) > 12:
            raise ERPUnavailable("O catálogo sincronizado não informou a contagem exata.")
        total = int(matched[1])
    return payload, total


def resolve_store(client: httpx.Client, store: ERPStore) -> str | None:
    accepted_names = (store.name, *store.source_aliases)
    name_filter = {"name": f"ilike.{store.name}"}
    if store.source_aliases:
        name_filter = {"or": "(" + ",".join(f"name.ilike.{name}" for name in accepted_names) + ")"}
    rows, total = read_rows(client, "stores", {
        "select": "id,name,provider", **name_filter, "provider": f"eq.{store.provider}", "limit": 2,
    }, count=True)
    if (total != 1 or len(rows) != 1 or rows[0].get("provider") != store.provider
            or str(rows[0].get("name")).casefold() not in {name.casefold() for name in accepted_names}):
        return None
    try:
        return str(UUID(rows[0]["id"]))
    except (KeyError, ValueError, TypeError, AttributeError):
        return None


def source_timestamp(value: object) -> datetime | None:
    if isinstance(value, str):
        try:
            stamp = datetime.fromisoformat(value)
            return stamp if stamp.tzinfo is not None else None
        except ValueError:
            pass
    return None


def read_recommendation_pages(client: httpx.Client, query: dict[str, str | int], total: int) -> list[dict]:
    rows = []
    cursor = ""
    while len(rows) < total:
        params = {**query, "id": f"gt.{cursor}"} if cursor else query
        page, _ = read_rows(client, "restock_recommendations", params)
        if not page or len(rows) + len(page) > total:
            raise ERPUnavailable("A lista de recomendações não corresponde à contagem do catálogo. Tente novamente.")
        for row in page:
            row_id = row.get("id")
            if not isinstance(row_id, str) or row_id <= cursor:
                raise ERPUnavailable("A leitura encontrou recomendações fora da ordem, repetidas ou sem identificação.")
            cursor = row_id
        rows.extend(page)
    return rows


def typed_signature(value: object) -> tuple:
    if isinstance(value, dict):
        return dict, tuple((key, typed_signature(item)) for key, item in sorted(value.items()))
    if isinstance(value, list):
        return list, tuple(typed_signature(item) for item in value)
    return type(value), value


def recommendations(client: httpx.Client, store: ERPStore, store_id: str) -> tuple[list[dict], datetime | None]:
    scope = {"store_id": f"eq.{store_id}", "provider": f"eq.{store.provider}", "suggested_quantity": "gt.0"}
    latest_query = {**scope, "select": "id,calculated_at", "order": "calculated_at.desc,id.desc", "limit": 1}
    latest, total = read_rows(client, "restock_recommendations", latest_query, count=True)
    if total == 0 and not latest:
        return [], None
    if total is None or total < 1 or len(latest) != 1:
        raise ERPUnavailable("A lista de recomendações não corresponde à contagem do catálogo.")
    if total > MAX_ROWS:
        raise ERPUnavailable("As recomendações excedem o limite de linhas do planejamento.")
    batch = source_timestamp(latest[0].get("calculated_at"))
    if batch is None:
        raise ERPUnavailable("A data da recomendação sincronizada não pôde ser conferida.")
    pages_query = {
        **scope, "select": RECOMMENDATION_FIELDS, "erp_products.store_id": f"eq.{store_id}",
        "erp_products.provider": f"eq.{store.provider}", "order": "id.asc", "limit": PAGE_SIZE,
    }
    rows = read_recommendation_pages(client, pages_query, total)
    # A releitura confere as quantidades e os dados do produto, inclusive alterações que preservam a contagem.
    verified = read_recommendation_pages(client, pages_query, total)
    after = read_rows(client, "restock_recommendations", latest_query, count=True)
    if (
        after != (latest, total)
        or not any(row["id"] == latest[0].get("id") for row in rows)
        or any(typed_signature(row) != typed_signature(copy) for row, copy in zip(rows, verified, strict=True))
    ):
        raise ERPUnavailable("As recomendações foram atualizadas durante a leitura. Tente novamente.")
    return rows, batch


def decimal_value(value: object) -> Decimal | None:
    if isinstance(value, (str, int, Decimal)) and not isinstance(value, bool):
        try:
            number = Decimal(value)
            return number if number.is_finite() else None
        except InvalidOperation:
            pass
    return None


def quantity(value: object) -> int | None:
    number = decimal_value(value)
    if number is not None and 0 <= number <= MAX_QUANTITY and number == number.to_integral_value():
        return int(number)
    return None


def source_text(value: object, limit: int) -> str | None:
    if isinstance(value, int) and not isinstance(value, bool):
        value = str(value)
    if isinstance(value, str) and 0 < len(value.strip()) <= limit:
        return value.strip()
    return None


def canonical_unit(value: object) -> str | None:
    if isinstance(value, dict):
        value = value.get("sigla")
    return CANONICAL_UNITS.get(normalize(value)) if isinstance(value, str) else None


def catalog_unit(product: dict, provider: str) -> str | None:
    return canonical_unit(product.get("cci_unit" if provider == "cci" else "tagplus_unit"))


def catalog_sku(product: dict, provider: str) -> str | None:
    if provider == "cci":
        return source_text(product.get("external_id"), 120)
    declared = (
        value for field in TAGPLUS_CODE_FIELDS
        if (value := product.get(field)) is not None and (not isinstance(value, str) or value.strip())
    )
    codes = [source_text(value, 120) for value in declared]
    if None in codes:
        raise ValueError("código comercial inválido no catálogo TagPlus")
    if len(set(codes)) > 1:
        raise ValueError("códigos comerciais divergentes no catálogo TagPlus")
    return codes[0] if codes else None


def list_stock(path: Path | None, store: ERPStore, page: int) -> dict:
    offset = (page - 1) * STOCK_VIEW_PAGE_SIZE
    with source_client(path) as client:
        store_id = resolve_store(client, store)
        if store_id is None:
            raise ERPUnavailable("A loja não está vinculada de forma única ao Estoque Operator.")
        rows, total = read_rows(client, "erp_products", {
            "select": STOCK_CATALOG_FIELDS, "store_id": f"eq.{store_id}",
            "provider": f"eq.{store.provider}", "order": "id.asc",
            "limit": STOCK_VIEW_PAGE_SIZE, "offset": offset,
        }, count=True)
    if total is None or len(rows) != min(STOCK_VIEW_PAGE_SIZE, max(0, total - offset)):
        raise ERPUnavailable("A sincronização retornou uma página de estoque incompleta.")
    items = []
    last_id = ""
    for row in rows:
        if (row.get("store_id"), row.get("provider")) != (store_id, store.provider):
            raise ERPUnavailable("O catálogo retornou estoque de outra loja ou ERP.")
        row_id = row.get("id")
        if not isinstance(row_id, str) or row_id <= last_id:
            raise ERPUnavailable("O catálogo retornou uma página de estoque repetida ou fora de ordem.")
        last_id = row_id
        try:
            code = catalog_sku(row, store.provider)
        except ValueError:
            code = None
        stock = decimal_value(row.get("stock"))
        items.append({
            "codigo": code, "descricao": source_text(row.get("description"), 1_000),
            "quantidade": stock if stock is not None and -MAX_QUANTITY <= stock <= MAX_QUANTITY else None,
            "unidade": catalog_unit(row, store.provider), "sincronizado_em": source_timestamp(row.get("synced_at")),
        })
    more = offset + len(rows) < total
    return {
        "loja_id": store.alias, "erp": store.provider, "pagina": page, "itens": items,
        "tem_proxima": more and page < MAX_STOCK_VIEW_PAGE, "limite_paginas": more and page >= MAX_STOCK_VIEW_PAGE,
    }


def catalog_cost(raw_cost: object) -> str | None:
    cost = decimal_value(raw_cost)
    if raw_cost is not None and (cost is None or not 0 < cost <= MAX_QUANTITY or cost != cost.quantize(CENT)):
        raise ValueError("custo de referência inválido no catálogo")
    return f"{cost:.2f}" if cost is not None else None


def validate_stock_csv(filename: str, contents: str, exported: int) -> None:
    if exported:
        try:
            row_count = sum(1 for _ in read_table(filename, contents.encode("utf-8"), set(FIELDS[:6])))
        except ValueError:
            raise ERPUnavailable("O CSV de estoque gerado não passou pela validação do planejamento.") from None
        if row_count != exported:
            raise ERPUnavailable("O leitor de estoque não reconheceu todas as linhas do CSV gerado.")


def stock_csv(rows: list[dict], store: ERPStore, store_id: str, batch: datetime | None) -> dict:
    usable = []
    omitted: Counter[str] = Counter()
    synced = []
    calculations = []
    occurrences: Counter[tuple[str, str]] = Counter()
    for row in rows:
        product = row.get("erp_products")
        if (
            (row.get("store_id"), row.get("provider")) != (store_id, store.provider) or not isinstance(product, dict)
            or (product.get("store_id"), product.get("provider")) != (store_id, store.provider)
            or not row.get("product_id") or product.get("id") != row.get("product_id")
            or not row.get("external_id") or product.get("external_id") != row.get("external_id")
        ):
            omitted["vínculo da recomendação com o catálogo não confirmado"] += 1
            continue
        unit = catalog_unit(product, store.provider)
        if not unit:
            omitted["unidade explícita ausente ou não reconhecida no catálogo"] += 1
            continue
        external_id = row["external_id"]
        try:
            sku = catalog_sku(product, store.provider)
        except ValueError as error:
            omitted[str(error)] += 1
            continue
        desc = source_text(row.get("description"), 1_000)
        if not sku or not desc:
            omitted["SKU comercial ou descrição ausente"] += 1
            continue
        occurrences[sku, unit] += 1
        current, suggested = quantity(row.get("current_stock")), quantity(row.get("suggested_quantity"))
        if current is None or not suggested or current + suggested > MAX_QUANTITY:
            omitted["saldo ou quantidade sugerida fora do formato inteiro compatível"] += 1
            continue
        try:
            cost_text = catalog_cost(product.get("cost_price"))
        except ValueError as error:
            omitted[str(error)] += 1
            continue
        product_sync = source_timestamp(product.get("synced_at"))
        calculated = source_timestamp(row.get("calculated_at"))
        usable.append(((sku, unit), (sku, unit, desc, current, current + suggested, cost_text, external_id,
                                    store.provider, calculated.isoformat() if calculated else "",
                                    product_sync.isoformat() if product_sync else ""),
                       product_sync, calculated))
    stream = io.StringIO(newline="")
    writer = csv.writer(stream, delimiter=";", lineterminator="\r\n")
    writer.writerow(FIELDS)
    exported = 0
    for key, values, timestamp, calculated in usable:
        if occurrences[key] > 1:
            omitted["SKU e unidade duplicados no catálogo"] += 1
            continue
        writer.writerow(values)
        synced.append(timestamp)
        calculations.append(calculated)
        exported += 1
    oldest_allowed = datetime.now(UTC) - STALE_AFTER
    warnings = [f"{count} linha(s) omitida(s) por {reason}." for reason, count in omitted.items()]
    if batch is None:
        warnings.append("Sem recomendações positivas calculadas para esta loja.")
    elif batch < oldest_allowed or any(value is None or value < oldest_allowed for value in calculations):
        warnings.append("Há recomendações com data ausente ou anterior a 48 horas. Confira as quantidades antes da compra.")
    if any(value is None or value < oldest_allowed for value in synced):
        warnings.append("Há itens exportados com sincronização ausente ou anterior a 48 horas.")
    if rows and not exported:
        warnings.append("Nenhuma recomendação pôde ser convertida em linha de estoque.")
    filename = f"estoque-{store.alias}.csv"
    contents = stream.getvalue() if exported else ""
    validate_stock_csv(filename, contents, exported)
    newest_sync = max((value for value in synced if value is not None), default=None)
    return {
        "csv": contents,
        "avisos": warnings,
        "origem": {
            "loja": store.alias, "nome": store.name, "provider": store.provider, "arquivo": filename,
            "recomendacoes": len(rows), "exportadas": exported, "calculated_at": batch.isoformat() if batch else None,
            "synced_at": newest_sync.isoformat() if newest_sync else None,
        },
    }
