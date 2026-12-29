"""Consulta de vendas e dos itens sincronizados ou retornados pelo ERP."""
import json
from datetime import UTC, datetime, timedelta
from decimal import Decimal

import httpx

from app.catalog.monthly_erp import MonthWindow, first_value, local_sale_timestamp, month_window, tagplus_client
from app.catalog.stock_erp import (
    ERPStore, ERPUnavailable, canonical_unit, decimal_value, read_rows, resolve_store, source_client,
    source_text, source_timestamp,
)
from app.catalog.tagplus_oauth import renewable_tagplus_access
from app.config import Settings

SALES_PAGE_SIZE = 25
CCI_SALE_BATCH_SIZE = 250
MAX_PAGE = 1000
CCI_COLUMNS = (
    "id,store_id,sale_number,sold_at,sold_time,product_external_id,description,unit,quantity,"
    "line_total,returned_at,synced_at,status:raw_data->STATUS"
)


def display_unit(value: object) -> str | None:
    if isinstance(value, dict):
        value = value.get("sigla")
    return canonical_unit(value) or source_text(value, 20)


def display_number(value: object) -> Decimal | None:
    number = decimal_value(value)
    return number if number is not None and abs(number) < 10**15 else None


def sale_item(*, sale, timestamp, sku, description, unit, quantity, total, status):
    return {
        "venda": source_text(sale, 160),
        "data": source_text(timestamp, 48),
        "codigo": source_text(sku, 120),
        "descricao": source_text(description, 1000),
        "unidade": display_unit(unit),
        "quantidade": display_number(quantity),
        "valor": display_number(total),
        "situacao": source_text(status, 120),
    }


def cci_page(settings: Settings, store: ERPStore, window: MonthWindow, page: int):
    offset = (page - 1) * SALES_PAGE_SIZE
    end_date = window.end.date() + timedelta(days=1) if window.partial else window.end.date()
    with source_client(settings.erp_source_env_file) as client:
        store_id = resolve_store(client, store)
        if store_id is None:
            raise ERPUnavailable("A loja CCI não está vinculada de forma única ao Estoque Operator.")
        rows, total = read_rows(client, "cci_sales_items", {
            "select": CCI_COLUMNS,
            "store_id": f"eq.{store_id}",
            "and": f"(sold_at.gte.{window.start.date()},sold_at.lt.{end_date})",
            "order": "sold_at.desc,sold_time.desc.nullslast,id.desc",
            "limit": SALES_PAGE_SIZE,
            "offset": offset,
        }, count=True)
    if total is None or len(rows) != min(SALES_PAGE_SIZE, max(0, total - offset)):
        raise ERPUnavailable("A sincronização CCI retornou uma página incompleta.")
    if any(row.get("store_id") != store_id for row in rows):
        raise ERPUnavailable("As vendas CCI retornaram dados de outra loja.")
    sync_dates = []
    items = []
    omitted = 0
    for row in rows:
        sold_on = row.get("sold_at")
        sold_time = row.get("sold_time")
        raw_timestamp = f"{sold_on}T{sold_time}" if sold_time else sold_on
        timestamp = local_sale_timestamp(raw_timestamp)
        if timestamp is None or not window.start <= timestamp < window.end:
            omitted += 1
            continue
        if synced := source_timestamp(row.get("synced_at")):
            sync_dates.append(synced)
        items.append(sale_item(
            sale=row.get("sale_number"),
            timestamp=timestamp.isoformat() if sold_time else sold_on,
            sku=row.get("product_external_id"), description=row.get("description"), unit=row.get("unit"),
            quantity=row.get("quantity"), total=row.get("line_total"),
            status="Devolução registrada" if row.get("returned_at") else row.get("status"),
        ))
    return items, offset + len(rows) < total, max(sync_dates, default=None), omitted


def complete_item_sum(items: list[dict]) -> Decimal | None:
    if items and all(item["valor"] is not None for item in items):
        return sum((item["valor"] for item in items), Decimal(0))
    return None


def cci_sales_page(settings: Settings, store: ERPStore, window: MonthWindow, page: int):
    """Percorre itens na ordem da chave da venda até concluir a página."""
    start = (page - 1) * SALES_PAGE_SIZE
    end = start + SALES_PAGE_SIZE
    end_date = window.end.date() + timedelta(days=1) if window.partial else window.end.date()
    sales = []
    sync_dates = []
    omitted = offset = 0
    index = -1
    previous_key = None
    previous_row = None
    expected_total = None
    with source_client(settings.erp_source_env_file) as client:
        store_id = resolve_store(client, store)
        if store_id is None:
            raise ERPUnavailable("A loja CCI não está vinculada de forma única ao Estoque Operator.")
        while True:
            # Releia a fronteira para detectar deslocamento ou edição em uma sincronização concorrente.
            batch_offset = offset - 1 if previous_row is not None else offset
            rows, total = read_rows(client, "cci_sales_items", {
                "select": CCI_COLUMNS + ",unit_price,discount_amount,updated_at",
                "store_id": f"eq.{store_id}",
                "and": f"(sold_at.gte.{window.start.date()},sold_at.lt.{end_date})",
                # Mantém a mesma venda contígua, inclusive quando um lote termina no meio dela.
                "order": "sold_at.desc,sale_number.desc.nullslast,sold_time.desc.nullslast,id.desc",
                "limit": CCI_SALE_BATCH_SIZE,
                "offset": batch_offset,
            }, count=True)
            if total is None or len(rows) != min(CCI_SALE_BATCH_SIZE, max(0, total - batch_offset)):
                raise ERPUnavailable("A sincronização CCI retornou uma página incompleta.")
            if any(row.get("store_id") != store_id for row in rows):
                raise ERPUnavailable("As vendas CCI retornaram dados de outra loja.")
            if previous_row is not None and (total != expected_total or not rows or rows[0] != previous_row):
                raise ERPUnavailable("As vendas CCI mudaram durante a consulta. Atualize para tentar novamente.")
            expected_total = total
            if previous_row is not None:
                rows = rows[1:]
            if rows:
                previous_row = rows[-1]
            for position, row in enumerate(rows, offset):
                sold_on, sold_time = row.get("sold_at"), row.get("sold_time")
                timestamp = local_sale_timestamp(f"{sold_on}T{sold_time}" if sold_time else sold_on)
                if timestamp is None or not window.start <= timestamp < window.end:
                    if page == 1 or index >= start:
                        omitted += 1
                    continue
                number = source_text(row.get("sale_number"), 160)
                # O conector fornece número, data e hora da compra. Horários distintos
                # evitam unir vendas que reutilizaram o mesmo número no mesmo dia.
                key = (sold_on, row["sale_number"], sold_time) if number else ("item", position)
                if key != previous_key:
                    previous_key = key
                    index += 1
                    if index >= end:
                        return sales, True, max(sync_dates, default=None), omitted
                    if index >= start:
                        sales.append({"numero": number, "data": timestamp.isoformat() if sold_time else sold_on,
                                      "valor_total": None, "itens": []})
                if index < start:
                    continue
                if synced := source_timestamp(row.get("synced_at")):
                    sync_dates.append(synced)
                line = sale_item(
                    sale=number, timestamp=timestamp.isoformat() if sold_time else sold_on,
                    sku=row.get("product_external_id"), description=row.get("description"), unit=row.get("unit"),
                    quantity=row.get("quantity"), total=row.get("line_total"),
                    status="Devolução registrada" if row.get("returned_at") else row.get("status"),
                )
                line["preco_unitario"] = display_number(row.get("unit_price"))
                line["desconto"] = display_number(row.get("discount_amount"))
                sales[-1]["itens"].append(line)
            offset += len(rows)
            if offset >= total:
                return sales, False, max(sync_dates, default=None), omitted


def sales_tagplus_token(settings: Settings, store: ERPStore, now: datetime, *, rejected_token: str | None = None) -> str:
    path = settings.tagplus_credential_source_env_file or settings.erp_source_env_file
    if path is None:
        raise ERPUnavailable("Configure a origem das credenciais TagPlus vinculadas à loja no servidor.")
    with source_client(path) as client:
        store_id = resolve_store(client, store)
        if store_id is None:
            raise ERPUnavailable("A credencial TagPlus não está vinculada de forma única à loja selecionada.")
        return renewable_tagplus_access(client, store_id, path, now, rejected_token=rejected_token)


def _tagplus_scope_denied(response: httpx.Response) -> bool:
    try:
        error = response.json()
    except ValueError:
        return False
    return isinstance(error, dict) and error.get("error_code") == "escopo_nao_autorizado"


def tagplus_page(settings: Settings, store: ERPStore, window: MonthWindow, now: datetime, page: int,
                 *, grouped: bool = False):
    token = sales_tagplus_token(settings, store, now)
    first_day = window.start.date() - timedelta(days=1)
    last_day = window.end.date() + timedelta(days=1)
    params = {
        "fields": "*", "page": page, "per_page": SALES_PAGE_SIZE,
        "since": f"{first_day} 00:00:00", "until": f"{last_day} 23:59:59",
    }
    headers = {"Authorization": f"Bearer {token}", "X-Api-Version": "2.0",
               "X-Data-Filter": "data_confirmacao", "Accept": "application/json"}
    with tagplus_client() as client:
        try:
            response = client.get("/vendas", headers=headers, params=params)
            if response.status_code == 401 and not _tagplus_scope_denied(response):
                replacement = sales_tagplus_token(settings, store, now, rejected_token=token)
                response = client.get("/vendas", headers={**headers, "Authorization": f"Bearer {replacement}"}, params=params)
            if response.status_code in {401, 403}:
                raise ERPUnavailable("O TagPlus não autorizou a consulta de vendas.")
            response.raise_for_status()
            rows = json.loads(response.content, parse_float=Decimal)
        except (httpx.HTTPError, ValueError):
            raise ERPUnavailable("O TagPlus não respondeu à consulta de vendas.") from None
    if not isinstance(rows, list) or len(rows) > SALES_PAGE_SIZE or any(not isinstance(row, dict) for row in rows):
        raise ERPUnavailable("O TagPlus devolveu uma página de vendas inválida.")
    sales = []
    items = []
    omitted = 0
    for row in rows:
        confirmed_at = row.get("data_confirmacao")
        timestamp = local_sale_timestamp(confirmed_at)
        if (timestamp is None or not window.start <= timestamp < window.end
                or window.partial and timestamp.date() == window.end.date() and len(confirmed_at.strip()) == 10):
            omitted += 1
            continue
        lines = row.get("itens")
        if not isinstance(lines, list) or any(not isinstance(item, dict) for item in lines):
            raise ERPUnavailable("O TagPlus devolveu uma venda sem uma lista válida de itens.")
        if not lines:
            omitted += 1
            continue
        sale_lines = []
        for item in lines:
            product = item.get("produto")
            product = product if isinstance(product, dict) else {}
            line_total = first_value(item, "valor_subtotal", "valor_total")
            if grouped and line_total is None:
                line_total = first_value(item, "subtotal", "total_item")
            line = sale_item(
                sale=first_value(row, "numero", "numero_venda", "id"),
                timestamp=timestamp.isoformat(),
                sku=first_value(product, "codigo", "id") or first_value(item, "produto_id", "id_produto"),
                description=first_value(item, "descricao") or first_value(product, "descricao", "nome"),
                unit=first_value(item, "unidade_saida", "unidade", "un"),
                quantity=first_value(item, "qtd", "quantidade"), total=line_total,
                status=first_value(item, "status", "situacao") or first_value(row, "status", "situacao"),
            )
            if grouped:
                line["preco_unitario"] = display_number(first_value(item, "valor_unitario", "preco_unitario"))
                line["desconto"] = display_number(first_value(item, "valor_desconto", "desconto"))
            sale_lines.append(line)
        if grouped:
            sales.append({
                "numero": sale_lines[0]["venda"], "data": timestamp.isoformat(), "itens": sale_lines,
                "valor_total": display_number(first_value(
                    row, "valor_total_nota", "valor_total", "total_venda", "total",
                )),
            })
        else:
            items.extend(sale_lines)
    # A API não informa a contagem total. Uma página cheia indica que vale tentar a próxima.
    return sales if grouped else items, len(rows) == SALES_PAGE_SIZE, None, omitted


def list_sales(settings: Settings, store: ERPStore, month: str, page: int, *, grouped: bool = False) -> dict:
    now = datetime.now(UTC)
    window = month_window(month, now)
    if store.provider == "cci":
        fetch_page = cci_sales_page if grouped else cci_page
        items, more, sync, omitted = fetch_page(settings, store, window, page)
    else:
        items, more, sync, omitted = tagplus_page(settings, store, window, now, page, grouped=grouped)
    if grouped:
        for sale in items:
            sale["soma_itens"] = complete_item_sum(sale["itens"])
    return {
        "loja_id": store.alias, "erp": store.provider, "mes": window.month, "pagina": page,
        "tem_proxima": more and page < MAX_PAGE, "limite_paginas": more and page >= MAX_PAGE,
        "sincronizado_em": sync, ("vendas" if grouped else "itens"): items,
        "vendas_omitidas": omitted,
    }
