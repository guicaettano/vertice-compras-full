"""Leitura direta dos ERPs, sem consultar o catálogo sincronizado."""
import json
import os
import re
import subprocess
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from decimal import Decimal

import httpx

from app.catalog.monthly_erp import MonthWindow, cci_movement, tagplus_client, tagplus_sales, tagplus_token
from app.catalog.stock_erp import (
    ERPStore, ERPUnavailable, canonical_unit, quantity, resolve_store, source_client, source_text, source_timestamp,
)
from app.config import ROOT, Settings

PRODUCT_LIMIT = 20_000
SALES_LIMIT = 100_000
TAGPLUS_PAGE_SIZE = 100


def cci_snapshot(settings: Settings, window: MonthWindow) -> dict:
    connector, env_file = settings.cci_connector_dir, settings.cci_env_file
    if not connector or not env_file or not env_file.is_file() or not (connector / "dist/firebird.js").is_file():
        raise ERPUnavailable("Configure o conector CCI compilado e o arquivo Firebird no servidor.")
    try:
        runtime_environment = {name: value for name, value in os.environ.items()
                               if name.upper() in {"PATH", "SYSTEMROOT", "WINDIR", "TEMP", "TMP"}}
        process = subprocess.run(
            [settings.cci_node_executable, str(ROOT / "scripts/cci-demand.cjs"), str(connector.resolve()),
             str(env_file.resolve()), window.start.date().isoformat(), window.end.date().isoformat()],
            check=True, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=65,
            env=runtime_environment,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        payload = json.loads(process.stdout, parse_float=Decimal)
    except (OSError, subprocess.SubprocessError, ValueError):
        raise ERPUnavailable("O conector CCI não conseguiu ler o estoque e as vendas no Firebird.") from None
    if not isinstance(payload, dict):
        raise ERPUnavailable("O conector CCI devolveu uma leitura inválida.")
    for key, limit in (("products", PRODUCT_LIMIT), ("sales", SALES_LIMIT)):
        rows = payload.get(key)
        if not isinstance(rows, list) or len(rows) > limit or any(not isinstance(row, dict) for row in rows):
            raise ERPUnavailable("A leitura do conector CCI está incompleta ou excede o limite.")
    return payload


def catalog_entry(catalog, row, external_id, observed_at):
    product_id = source_text(external_id, 120)
    if not product_id or product_id in catalog:
        raise ERPUnavailable("O ERP retornou um produto sem identificador único.")
    catalog[product_id] = {**row, "synced_at": observed_at}


def read_cci(settings: Settings, window: MonthWindow, observed_at: str):
    snapshot = cci_snapshot(settings, window)
    catalog = {}
    for row in snapshot["products"]:
        values = row.get("units")
        units = {canonical_unit(value) for value in values if value is not None and value != ""} if isinstance(values, list) else set()
        unit = next(iter(units)) if len(units) == 1 else None
        catalog_entry(catalog, {**row, "cci_unit": unit}, row.get("external_id"), observed_at)
    return catalog, [cci_movement(row, window) for row in snapshot["sales"]]


def direct_tagplus_token(settings: Settings, now: datetime) -> str:
    token = settings.tagplus_access_token
    expiry = settings.tagplus_token_expires_at
    expires_at = source_timestamp(expiry)
    if not token or not re.fullmatch(r"[A-Za-z0-9._~+/=-]{1,8192}", token):
        raise ERPUnavailable("Configure o token de leitura do TagPlus no servidor.")
    if expiry and (expires_at is None or expires_at <= now):
        raise ERPUnavailable("O token direto do TagPlus está vencido ou tem uma data de validade inválida.")
    return token


def tagplus_stock(row: dict):
    values = [row.get(key) for key in ("qtd_revenda", "quantidade_estoque", "saldo_estoque")]
    nested = row.get("estoque")
    if isinstance(nested, dict):
        values.append(nested.get("qtd_revenda"))
        if not any(value is not None and value != "" for value in values):
            values.extend(nested.get(key) for key in ("quantidade", "saldo"))
    else:
        values.append(nested)
    quantities = {quantity(value) for value in values if value is not None and value != ""}
    return next(iter(quantities)) if len(quantities) == 1 else None


def tagplus_purchase_unit(row: dict):
    if "unidade_entrada" not in row and "unidade_saida" not in row:
        return canonical_unit(row.get("unidade"))
    purchase = canonical_unit(row.get("unidade_entrada"))
    sales = canonical_unit(row.get("unidade_saida"))
    generic = row.get("unidade")
    conversion = row.get("taxa_conversao_saida")
    if (purchase and purchase == sales and (generic is None or generic == "" or canonical_unit(generic) == purchase)
            and conversion in (None, "", 1, "1", "1.0", "1.00")):
        return purchase
    return None


def read_tagplus_products(client: httpx.Client, token: str, observed_at: str):
    headers = {"Authorization": f"Bearer {token}", "X-Api-Version": "2.0", "Accept": "application/json"}
    catalog = {}
    for page in range(1, PRODUCT_LIMIT // TAGPLUS_PAGE_SIZE + 2):
        try:
            response = client.get("/produtos", headers=headers,
                                  params={"fields": "*", "page": page, "per_page": TAGPLUS_PAGE_SIZE})
            if response.status_code in (401, 403):
                raise ERPUnavailable("Confira o token e a autorização de leitura de produtos no TagPlus.")
            response.raise_for_status()
            rows = json.loads(response.content, parse_float=Decimal)
        except (httpx.HTTPError, ValueError):
            raise ERPUnavailable("O TagPlus não completou a leitura do catálogo de produtos.") from None
        if not isinstance(rows, list) or len(rows) > TAGPLUS_PAGE_SIZE or any(not isinstance(row, dict) for row in rows):
            raise ERPUnavailable("O TagPlus devolveu uma página de produtos inválida.")
        for row in rows:
            catalog_entry(catalog, {
                "description": row.get("descricao") or row.get("nome") or row.get("name"),
                "stock": tagplus_stock(row), "cost_price": row.get("custo_utilizado") or row.get("valor_custo"),
                "tagplus_unit": tagplus_purchase_unit(row), "ativo": row.get("ativo"),
                "tagplus_code": row.get("codigo"), "tagplus_code_alt": row.get("code"),
                "tagplus_code_internal": row.get("codigo_interno"),
            }, row.get("id"), observed_at)
        if len(catalog) > PRODUCT_LIMIT:
            break
        if len(rows) < TAGPLUS_PAGE_SIZE:
            return catalog
    raise ERPUnavailable("O catálogo do TagPlus excede o limite da análise.")


def configured_tagplus_token(
    settings: Settings, store: ERPStore, now: datetime, *, expected_store_id: str | None = None,
) -> str:
    if not settings.tagplus_access_token and settings.tagplus_credential_source_env_file:
        with source_client(settings.tagplus_credential_source_env_file) as credentials:
            store_id = resolve_store(credentials, store)
            if not store_id or (expected_store_id is not None and store_id != expected_store_id):
                raise ERPUnavailable("A credencial TagPlus não está vinculada de forma única à loja selecionada.")
            return tagplus_token(credentials, store_id, now)
    return direct_tagplus_token(settings, now)


def read_direct(settings: Settings, store: ERPStore, window: MonthWindow, now: datetime):
    observed_at = now.isoformat()
    if store.provider == "cci":
        return read_cci(settings, window, observed_at)
    token = configured_tagplus_token(settings, store, now)

    def load_catalog():
        with tagplus_client() as client:
            return read_tagplus_products(client, token, observed_at)

    if window.start >= window.end:
        return load_catalog(), []
    # The catalog is independent of the two ordered, consistent sales scans.
    with ThreadPoolExecutor(max_workers=1) as worker:
        catalog = worker.submit(load_catalog)
        with tagplus_client() as client:
            movements = tagplus_sales(client, token, window)
        return catalog.result(), movements
