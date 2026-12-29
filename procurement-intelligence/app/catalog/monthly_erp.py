"""Ferramentas somente leitura para vendas mensais e estoque sincronizado."""
import json
import re
from collections.abc import Callable, Iterator
from dataclasses import asdict, dataclass
from datetime import UTC, date, datetime, time, timedelta
from decimal import Decimal
from zoneinfo import ZoneInfo

import httpx

from app.catalog.stock_erp import (
    ERPUnavailable, ERPStore, PAGE_SIZE, STOCK_CATALOG_FIELDS, canonical_unit, quantity, read_rows, source_text, source_timestamp,
    typed_signature,
)
from app.normalization.text_normalizer import fold, normalize

BAHIA = ZoneInfo("America/Bahia")
TAGPLUS_URL = "https://api.tagplus.com.br"
SALES_PAGE_SIZE = 100
MAX_SALES_PAGES = 1_000
MAX_SALES = 100_000
CANCELLED = re.compile(r"cancel|estorn|anulad")
RETURNED = re.compile(r"devol")
CCI_DISCOUNT_PREFIX = "desconto no total da venda"
CCI_FIELDS = (
    "id,store_id,item_external_id,sale_number,product_external_id,description,sold_at,sold_time,unit,quantity,returned_at,synced_at,"
    "sale_status:raw_data->STATUS,sale_cancelled:raw_data->CANCELADO,"
    "return_quantity:raw_data->QUANT_DEVOLVIDA,full_return:raw_data->DEVOLUCAO_INTEGRAL"
)
CATALOG_FIELDS = STOCK_CATALOG_FIELDS + ",cost_price"


@dataclass(frozen=True)
class MonthWindow:
    month: str
    start: datetime
    end: datetime
    partial: bool


def month_window(month: str, now: datetime) -> MonthWindow:
    if not re.fullmatch(r"[0-9]{4}-[0-9]{2}", month):
        raise ValueError("Informe o mês no formato YYYY-MM.")
    try:
        first = date.fromisoformat(f"{month}-01")
    except ValueError:
        raise ValueError("Informe um mês válido no formato YYYY-MM.") from None
    local_now = now.astimezone(BAHIA)
    start = datetime.combine(first, time.min, tzinfo=BAHIA)
    if start > local_now:
        raise ValueError("O mês solicitado ainda não começou em America/Bahia.")
    partial = (first.year, first.month) == (local_now.year, local_now.month)
    if partial:
        end = local_now
    else:
        next_month = date(first.year + (first.month == 12), first.month % 12 + 1, 1)
        end = datetime.combine(next_month, time.min, tzinfo=BAHIA)
    return MonthWindow(month, start, end, partial)


@dataclass(frozen=True)
class SaleMovement:
    key: str | None
    external_id: str | None
    sold_at: datetime | None
    unit: object
    quantity: object
    inactive: bool
    partial_return: object = None
    issue: str | None = None
    sale_id: str | None = None
    line_id: str | None = None
    non_product_discount: bool = False


def flag(value: object) -> bool:
    return value is True or type(value) is int and value == 1 or (
        isinstance(value, str) and fold(value.strip()) in {"1", "true", "sim", "s"}
    )


def status_matches(pattern: re.Pattern, *values: object) -> bool:
    return any(isinstance(value, str) and pattern.search(fold(value)) for value in values)


def local_sale_timestamp(value: object) -> datetime | None:
    if isinstance(value, str) and re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}(?:[T ].+)?", value.strip()):
        try:
            stamp = datetime.fromisoformat(value.strip())
            return stamp.astimezone(BAHIA) if stamp.tzinfo else stamp.replace(tzinfo=BAHIA)
        except ValueError:
            pass
    return None


def read_scope(client: httpx.Client, table: str, filters: dict[str, str], fields: str, total: int) -> list[dict]:
    rows = []
    cursor = ""
    while len(rows) < total:
        query = {**filters, "select": fields, "order": "id.asc", "limit": PAGE_SIZE}
        if cursor:
            query["id"] = f"gt.{cursor}"
        page, _ = read_rows(client, table, query)
        if not page or len(rows) + len(page) > total:
            raise ERPUnavailable("A fonte retornou páginas incompletas. Repita a leitura.")
        for row in page:
            row_id = row.get("id")
            if not isinstance(row_id, str) or row_id <= cursor:
                raise ERPUnavailable("A fonte retornou páginas repetidas ou fora da ordem.")
            cursor = row_id
        rows.extend(page)
    return rows


def scoped_pages(client: httpx.Client, table: str, filters: dict[str, str], fields: str) -> list[dict]:
    count_query = {**filters, "select": "id", "order": "id.desc", "limit": 1}
    first, total = read_rows(client, table, count_query, count=True)
    if total is None or total > MAX_SALES or len(first) != bool(total):
        raise ERPUnavailable("A fonte não confirmou uma contagem de leitura dentro do limite.")
    rows = read_scope(client, table, filters, fields, total)
    verified = read_scope(client, table, filters, fields, total)
    last, count_after = read_rows(client, table, count_query, count=True)
    if (
        first != last or total != count_after or (rows and first[0].get("id") != rows[-1]["id"])
        or any(typed_signature(row) != typed_signature(copy) for row, copy in zip(rows, verified, strict=True))
    ):
        raise ERPUnavailable("A fonte mudou durante a paginação. Repita a leitura.")
    return rows


def cci_sales(client: httpx.Client, store_id: str, window: MonthWindow) -> Iterator[SaleMovement]:
    end_date = window.end.date()
    if window.end.time() != time.min:
        end_date += timedelta(days=1)
    filters = {"store_id": f"eq.{store_id}",
               "and": f"(sold_at.gte.{window.start.date()},sold_at.lt.{end_date})"}
    for row in scoped_pages(client, "cci_sales_items", filters, CCI_FIELDS):
        if row.get("store_id") != store_id:
            raise ERPUnavailable("Vendas CCI de origem diferente da loja selecionada.")
        yield cci_movement(row, window)


def cci_movement(row: dict, window: MonthWindow) -> SaleMovement:
    inactive = flag(row.get("sale_cancelled")) or status_matches(CANCELLED, row.get("sale_status"))
    return_marker = bool(row.get("returned_at")) or status_matches(RETURNED, row.get("sale_status"))
    returned = row.get("return_quantity")
    sold_on = row.get("sold_at")
    sold_time = row.get("sold_time")
    sold_at = local_sale_timestamp(f"{sold_on}T{sold_time}" if sold_time else sold_on)
    issue = None
    if sold_at is None or window.partial and sold_at.date() == window.end.date() and not sold_time:
        issue = "Horário da venda CCI não foi confirmado no mês aberto."
    if not inactive and flag(row.get("full_return")):
        if returned is not None and quantity(row.get("quantity")) != quantity(returned):
            issue = "Marcadores de devolução integral e quantidade devolvida divergem no CCI."
        else:
            inactive = True
    elif not inactive and return_marker and (returned is None or quantity(returned) == 0):
        issue = "Devolução marcada no CCI sem quantidade devolvida comprovada."
    product = row.get("product_external_id")
    missing_product = product is None or isinstance(product, str) and not product.strip()
    description = normalize(source_text(row.get("description"), 1000) or "") if missing_product else ""
    return SaleMovement(
        key=source_text(row.get("item_external_id"), 160),
        external_id=source_text(product, 120),
        sold_at=sold_at, unit=row.get("unit"), quantity=row.get("quantity"), inactive=inactive,
        partial_return=returned, issue=issue, sale_id=source_text(row.get("sale_number"), 160),
        line_id=source_text(row.get("item_external_id"), 160),
        non_product_discount=(description == CCI_DISCOUNT_PREFIX or description.startswith(CCI_DISCOUNT_PREFIX + " ")),
    )


def tagplus_connection(client: httpx.Client, store_id: str, *, renewal: bool = False) -> dict:
    fields = "store_id,access_token,expires_at"
    if renewal:
        fields += ",id,refresh_token,updated_at"
    rows, count = read_rows(client, "tagplus_connections", {
        "select": fields, "store_id": f"eq.{store_id}", "limit": 2,
    }, count=True)
    if count != 1 or len(rows) != 1 or rows[0].get("store_id") != store_id:
        raise ERPUnavailable("A conexão TagPlus desta loja não foi encontrada de forma inequívoca.")
    return rows[0]


def valid_tagplus_access(connection: dict, now: datetime) -> str | None:
    expires = source_timestamp(connection.get("expires_at"))
    token = source_text(connection.get("access_token"), 8_192)
    if expires and expires > now.astimezone(UTC) and token and re.fullmatch(r"[A-Za-z0-9._~+/=-]+", token):
        return token
    return None


def tagplus_token(client: httpx.Client, store_id: str, now: datetime) -> str:
    token = valid_tagplus_access(tagplus_connection(client, store_id), now)
    if token is None:
        raise ERPUnavailable("Credencial TagPlus ausente ou expirada. Atualize a conexão no Estoque Operator.")
    return token


def tagplus_client() -> httpx.Client:
    return httpx.Client(base_url=TAGPLUS_URL, timeout=30, trust_env=False)


def first_value(row: dict, *fields: str) -> object:
    return next((value for field in fields if (value := row.get(field)) is not None and value != ""), None)


def alias_value(values: list, normalizer: Callable) -> tuple[object, bool]:
    reported = [value for value in values if value is not None and value != ""]
    normalized = {normalizer(value) for value in reported}
    conflict = len(reported) > 1 and (len(normalized) != 1 or None in normalized)
    return (reported[0] if reported else None), conflict


def tagplus_movements(sale: dict, sale_id: str | None, window: MonthWindow) -> list[SaleMovement]:
    statuses = (sale.get("status"), sale.get("situacao"), sale.get("estado"))
    sale_cancelled = status_matches(CANCELLED, *statuses) or flag(sale.get("cancelado"))
    sale_returned = status_matches(RETURNED, *statuses) or flag(sale.get("devolvido")) or bool(sale.get("devolvido_em"))
    raw_time = sale.get("data_confirmacao")
    sold_at = local_sale_timestamp(raw_time)
    issue = None
    if sold_at is None:
        issue = "Venda TagPlus sem data de confirmação verificável."
    elif window.partial and sold_at.date() == window.end.date() and len(str(raw_time).strip()) == 10:
        issue = "Horário da venda TagPlus não foi confirmado no mês aberto."
    items = sale.get("itens")
    if not isinstance(items, list) or not items:
        key = f"{sale_id}:sem_itens" if sale_id else None
        return [SaleMovement(key, None, sold_at, None, None, sale_cancelled or sale_returned,
                             issue="Venda TagPlus sem itens verificáveis.", sale_id=sale_id)]
    movements = []
    for index, row in enumerate(items):
        if not isinstance(row, dict):
            movements.append(SaleMovement(None, None, sold_at, None, None, sale_cancelled or sale_returned,
                                          issue="Item TagPlus inválido.", sale_id=sale_id))
            continue
        product = row.get("produto")
        product = product if isinstance(product, dict) else {}
        identifiers = {value for raw in (product.get("id"), row.get("produto_id"), row.get("id_produto"))
                       if (value := source_text(raw, 120))}
        external_id = next(iter(identifiers), None) if len(identifiers) == 1 else None
        item_id = source_text(row.get("id"), 160)
        # O índice só é usado em uma venda identificada; cargas divergentes da mesma venda são rejeitadas.
        key = f"{sale_id}:id:{item_id}" if sale_id and item_id else f"{sale_id}:posição:{index}" if sale_id else None
        unit, unit_conflict = alias_value(
            [row.get("unidade_saida"), row.get("unidade"), row.get("un"), product.get("unidade")], canonical_unit,
        )
        sold, sold_conflict = alias_value([row.get("qtd"), row.get("quantidade")], quantity)
        returned, return_conflict = alias_value([row.get("quantidade_devolvida"), row.get("qtd_devolvida")], quantity)
        cancelled = sale_cancelled or status_matches(CANCELLED, row.get("status"), row.get("situacao")) or flag(row.get("cancelado"))
        returned_marker = sale_returned or status_matches(RETURNED, row.get("status"), row.get("situacao")) or (
            flag(row.get("devolvido")) or bool(row.get("devolvido_em"))
        )
        line_issue = issue
        if unit_conflict or sold_conflict or return_conflict:
            line_issue = "Campos de quantidade, devolução ou unidade divergentes no item TagPlus."
        elif returned_marker and returned is not None and quantity(returned) == 0:
            line_issue = "TagPlus marcou devolução com quantidade devolvida igual a zero."
        inactive = cancelled or (returned_marker and returned is None and line_issue is None)
        movements.append(SaleMovement(
            key, external_id, sold_at, unit, sold, inactive, partial_return=returned, issue=line_issue,
            sale_id=sale_id, line_id=item_id,
        ))
    return movements


def read_tagplus_sales(client: httpx.Client, token: str, window: MonthWindow) -> list[SaleMovement]:
    # A margem no filtro remoto protege fronteiras de fuso; o agente aplica o corte Bahia exato.
    first_day = window.start.date() - timedelta(days=1)
    last_day = window.end.date() + timedelta(days=1)
    headers = {"Authorization": f"Bearer {token}", "X-Api-Version": "2.0",
               "X-Data-Filter": "data_confirmacao", "Accept": "application/json"}
    seen = {}
    seen_pages = set()
    collected = []
    for page in range(1, MAX_SALES_PAGES + 1):
        params = {
            "fields": "*", "page": page, "per_page": SALES_PAGE_SIZE,
            "since": f"{first_day} 00:00:00", "until": f"{last_day} 23:59:59",
        }
        try:
            response = client.get("/vendas", params=params, headers=headers)
            if response.status_code in {401, 403}:
                raise ERPUnavailable("A conexão TagPlus não autorizou a leitura. Confira a conexão no Estoque Operator.")
            response.raise_for_status()
            payload = json.loads(response.content, parse_float=Decimal)
        except (httpx.HTTPError, ValueError):
            raise ERPUnavailable("A ferramenta de vendas TagPlus não respondeu à leitura.") from None
        if not isinstance(payload, list) or any(not isinstance(row, dict) for row in payload):
            raise ERPUnavailable("A ferramenta de vendas TagPlus retornou um formato inesperado.")
        if not payload:
            return collected
        page_signature = []
        for row in payload:
            sale_id = source_text(first_value(row, "id", "numero_venda"), 160)
            movements = tagplus_movements(row, sale_id, window)
            if len(collected) + len(movements) > MAX_SALES:
                raise ERPUnavailable("A ferramenta TagPlus excedeu o limite de itens de venda.")
            signature = typed_signature([asdict(movement) for movement in movements])
            if sale_id:
                if seen.setdefault(sale_id, signature) != signature:
                    raise ERPUnavailable("A ferramenta TagPlus retornou versões diferentes da mesma venda.")
            page_signature.append((sale_id, signature))
            collected.extend(movements)
        signature = tuple(page_signature)
        if signature in seen_pages:
            raise ERPUnavailable("A ferramenta TagPlus repetiu uma página de vendas. Repita a leitura.")
        seen_pages.add(signature)
    raise ERPUnavailable("A ferramenta TagPlus não concluiu a paginação dentro do limite de segurança.")


def tagplus_sales(client: httpx.Client, token: str, window: MonthWindow) -> list[SaleMovement]:
    first = read_tagplus_sales(client, token, window)
    second = read_tagplus_sales(client, token, window)
    if len(first) != len(second) or any(
        typed_signature(asdict(sale)) != typed_signature(asdict(copy)) for sale, copy in zip(first, second, strict=True)
    ):
        raise ERPUnavailable("As vendas TagPlus mudaram durante a leitura. Repita a consulta.")
    return first


def current_catalog(client: httpx.Client, store: ERPStore, store_id: str, *, fields: str = CATALOG_FIELDS) -> dict[str, dict]:
    products = {}
    filters = {"store_id": f"eq.{store_id}", "provider": f"eq.{store.provider}"}
    for row in scoped_pages(client, "erp_products", filters, fields):
        external_id = row.get("external_id")
        if ((row.get("store_id"), row.get("provider")) != (store_id, store.provider)
                or not isinstance(external_id, str) or not external_id or external_id in products):
            raise ERPUnavailable("Produto fora do escopo, sem identificador ou duplicado no catálogo sincronizado.")
        products[external_id] = row
    return products
