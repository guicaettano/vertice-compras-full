"""Entrada local de estoque e tabelas de oferta para gerar listas de compra."""
from collections import deque
from datetime import UTC, datetime
from pathlib import Path
from typing import Annotated, Any

from fastapi import APIRouter, Depends, File, Form, HTTPException, Request, Response, UploadFile
from starlette.datastructures import Headers
from starlette.datastructures import UploadFile as ParsedUploadFile
from starlette.responses import JSONResponse
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from app.api.dependencies import local_replenishments, settings
from app.api.demand_service import COMPARISON_PATH, local_or_demand_service
from app.catalog.monthly_erp import month_window
from app.catalog.stock_erp import ERPUnavailable, STORES, recommendations, resolve_store, source_client, stock_csv
from app.config import Settings
from app.pricing.monthly_agent import run_monthly_agent
from app.pricing.stock_replenishment import SupplierUpload, optimize_stock

router = APIRouter(
    prefix="/api/estoque", tags=["Estoque e compras"], dependencies=[Depends(local_replenishments)],
)
MAX_UPLOADS = 10
MAX_FILE_BYTES = 10 * 1024 * 1024
MAX_TOTAL_BYTES = 40 * 1024 * 1024
MAX_BODY_BYTES = MAX_TOTAL_BYTES + 1024 * 1024
MAX_COMPARISON_BYTES = 20 * 1024 * 1024


class StockUploadLimit:
    """Confere o tamanho do corpo antes de entregá-lo ao leitor multipart."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if (
            scope["type"] != "http" or scope["method"] != "POST"
            or (scope["path"].rstrip("/") != "/api/estoque/reposicao"
                and not scope["path"].startswith("/api/compras/v1/"))
        ):
            await self.app(scope, receive, send)
            return

        request = Request(scope, receive)
        hosted = getattr(request.state, "demand_service_store", None) is not None
        try:
            local_or_demand_service(request)
        except HTTPException as error:
            denied = JSONResponse({"detail": error.detail}, status_code=error.status_code, headers=error.headers)
            await denied(scope, receive, send)
            return

        if hosted and scope["path"] == COMPARISON_PATH:
            max_body_bytes = MAX_COMPARISON_BYTES + 1024 * 1024  # inclui os cabeçalhos multipart
            detail = "O corpo da comparação excede o limite de 21 MB."
        elif hosted:
            max_body_bytes = 64 * 1024
            detail = "O corpo da análise excede o limite de 64 KB."
        else:
            max_body_bytes = MAX_BODY_BYTES
            detail = "O corpo da importação excede o limite de 41 MB."
        size_error = JSONResponse({"detail": detail}, status_code=413)
        content_lengths = Headers(scope=scope).getlist("content-length")
        if content_lengths:
            declared = content_lengths[0]
            if len(content_lengths) != 1 or not declared.isascii() or not declared.isdecimal():
                invalid = JSONResponse({"detail": "Content-Length inválido."}, status_code=400)
                await invalid(scope, receive, send)
                return
            if len(declared.lstrip("0")) > 12 or int(declared[-12:]) > max_body_bytes:
                await size_error(scope, receive, send)
                return

        chunks: deque[bytes] = deque()
        total = 0
        while True:
            message = await receive()
            if message["type"] == "http.disconnect":
                return
            body = message.get("body", b"")
            total += len(body)
            if total > max_body_bytes:
                await size_error(scope, receive, send)
                return
            if body:
                chunks.append(body)
            if not message.get("more_body"):
                break

        replay_complete = False

        async def replay() -> Message:
            nonlocal replay_complete
            if replay_complete:
                return await receive()
            body = chunks.popleft() if chunks else b""
            replay_complete = not chunks
            return {"type": "http.request", "body": body, "more_body": not replay_complete}

        await self.app(scope, replay, send)


def read_upload(upload: UploadFile, remaining: int) -> tuple[str, bytes]:
    filename = Path((upload.filename or "").replace(chr(92), "/")).name
    if len(filename) > 255 or Path(filename).suffix.casefold() not in {".csv", ".xlsx"}:
        raise ValueError("Envie arquivos com nome válido e extensão .csv ou .xlsx.")
    limit = min(remaining, MAX_FILE_BYTES)
    contents = upload.file.read(limit + 1)
    if len(contents) > limit:
        raise HTTPException(413, f"{filename}: os arquivos devem respeitar 10 MB por arquivo e 40 MB no total.")
    return filename, contents


async def validate_upload_parts(request: Request) -> None:
    """Confere todas as partes do formulário já lido pelo FastAPI."""
    form = await request.form()
    stocks = form.getlist("estoque")
    if len(stocks) != 1 or not isinstance(stocks[0], ParsedUploadFile):
        raise ValueError("Envie uma única parte estoque com o arquivo de estoque.")
    for name, value in form.multi_items():
        if isinstance(value, ParsedUploadFile) and name not in {"estoque", "cotacoes"}:
            raise ValueError(f"Arquivo inesperado no campo {name}. Envie arquivos em estoque ou cotacoes.")


@router.get("/erp/lojas")
def erp_stores(config: Annotated[Settings, Depends(settings)], response: Response) -> dict:
    return erp_store_status(config, response)


def erp_store_status(config: Settings, response: Response, loja_id: str | None = None) -> dict:
    response.headers["Cache-Control"] = "no-store"
    stores = [STORES[loja_id]] if loja_id else STORES.values()
    available = set()
    warnings = []
    try:
        with source_client(config.erp_source_env_file) as client:
            for store in stores:
                if resolve_store(client, store):
                    available.add(store.alias)
    except ERPUnavailable as error:
        warnings.append(str(error))
    return {
        "lojas": [
            {"id": store.alias, "nome": store.name, "provider": store.provider, "disponivel": store.alias in available}
            for store in stores
        ],
        "avisos": warnings,
    }


@router.get("/erp/{loja}/estoque")
def erp_stock(loja: str, config: Annotated[Settings, Depends(settings)], response: Response) -> dict:
    response.headers["Cache-Control"] = "no-store"
    store = STORES.get(loja)
    if store is None:
        raise HTTPException(404, "Loja não reconhecida.")
    try:
        with source_client(config.erp_source_env_file) as client:
            store_id = resolve_store(client, store)
            if store_id is None:
                raise HTTPException(404, "Loja sem vínculo único no catálogo sincronizado.")
            rows, batch = recommendations(client, store, store_id)
        export = stock_csv(rows, store, store_id, batch)
    except ERPUnavailable as error:
        raise HTTPException(503, str(error)) from None
    if len(export["csv"].encode("utf-8")) > MAX_FILE_BYTES:
        raise HTTPException(413, "A exportação excede o limite de 10 MB do planejamento.")
    return export


@router.get("/erp/{loja}/mensal")
def monthly_erp_stock(loja: str, mes: str, config: Annotated[Settings, Depends(settings)], response: Response) -> dict:
    response.headers["Cache-Control"] = "no-store"
    store = STORES.get(loja)
    if store is None:
        raise HTTPException(404, "Loja não reconhecida.")
    now = datetime.now(UTC)
    window = month_window(mes, now)
    run = run_monthly_agent(config.erp_source_env_file, store, window, now, max_csv_bytes=MAX_FILE_BYTES)
    if run.status == "falhou":
        response.status_code = 503
    return run.view()


@router.post("/reposicao", dependencies=[Depends(validate_upload_parts)])
def plan_replenishment(
    estoque: Annotated[UploadFile, File()],
    config: Annotated[Settings, Depends(settings)],
    cotacoes: Annotated[list[UploadFile] | None, File()] = None,
    fornecedores: Annotated[list[str] | None, Form()] = None,
) -> dict[str, Any]:
    """Usa os arquivos da requisição para calcular a PR e as alocações disponíveis."""
    quotes = cotacoes or []
    names = [name.strip() for name in fornecedores or []]
    if len(quotes) != len(names) or len(quotes) > MAX_UPLOADS:
        raise ValueError("Informe um fornecedor por arquivo de cotação e envie até dez cotações.")
    if any(not name or len(name) > 150 for name in names):
        raise ValueError("Informe nomes de fornecedores preenchidos com até 150 caracteres.")

    stock_filename, stock = read_upload(estoque, MAX_TOTAL_BYTES)
    remaining = MAX_TOTAL_BYTES - len(stock)
    supplier_uploads = []
    for upload, supplier in zip(quotes, names, strict=True):
        filename, contents = read_upload(upload, remaining)
        supplier_uploads.append(SupplierUpload(supplier, filename, contents))
        remaining -= len(contents)
    return optimize_stock(stock_filename, stock, supplier_uploads, config)
