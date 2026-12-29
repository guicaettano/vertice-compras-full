"""Restringe a instância hospedada à demanda e à comparação direta pelo BFF."""
import re
from secrets import compare_digest

from fastapi import HTTPException, Request
from starlette.datastructures import MutableHeaders
from starlette.responses import JSONResponse
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from app.api.dependencies import local_replenishments
from app.catalog.stock_erp import STORES

API = "/api/compras/v1"
READ_PATHS = {f"{API}/vendas", f"{API}/estoque", f"{API}/configuracoes"}
ANALYSIS_PATH = f"{API}/ciclos/analisar"
COMPARISON_PATH = f"{API}/cotacoes/comparar"
JOB_PATH = re.compile(rf"{API}/ciclos/analises/(?:[a-f0-9]{{32}}|atual)")


class DemandServiceBoundary:
    def __init__(self, app: ASGIApp, token: str) -> None:
        self.app = app
        self.authorization = f"Bearer {token}".encode("ascii")

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        async def no_cache(message: Message) -> None:
            if message["type"] == "http.response.start":
                MutableHeaders(scope=message)["Cache-Control"] = "private, no-store"
            await send(message)

        request = Request(scope)
        method, path = request.method, scope["path"]
        polling = method == "GET" and JOB_PATH.fullmatch(path) is not None
        reading = method == "GET" and (path in READ_PATHS or polling)
        analyzing = method == "POST" and path == ANALYSIS_PATH
        comparing = method == "POST" and path == COMPARISON_PATH
        try:
            if not reading and not analyzing and not comparing:
                raise HTTPException(404, "Operação indisponível.")
            authorizations = request.headers.getlist("authorization")
            if len(authorizations) != 1 or not compare_digest(
                authorizations[0].encode("latin-1"), self.authorization,
            ):
                raise HTTPException(401, "Autenticação de serviço necessária.",
                                    headers={"WWW-Authenticate": "Bearer"})
            stores = request.headers.getlist("x-procurement-store")
            if len(stores) != 1 or stores[0] not in STORES:
                raise HTTPException(403, "Serviço sem autorização para a loja.")
            if (reading or comparing) and request.query_params.getlist("loja_id") != stores:
                raise HTTPException(403, "Serviço sem autorização para a loja.")
            request.state.demand_service_store = stores[0]
            if analyzing or polling or comparing:
                actors = request.headers.getlist("x-procurement-actor")
                if len(actors) != 1 or not re.fullmatch(r"[!-~](?:[ -~]{0,148}[!-~])?", actors[0]):
                    raise HTTPException(403, "Operador de demanda inválido.")
                request.state.demand_service_actor = actors[0]
            if comparing and request.headers.get("content-type", "").partition(";")[0].lower() != "multipart/form-data":
                raise HTTPException(415, "Envie as cotações em um formulário multipart.")
        except HTTPException as error:
            response = JSONResponse({"detail": error.detail}, status_code=error.status_code, headers=error.headers)
            await response(scope, receive, no_cache)
            return
        await self.app(scope, receive, no_cache)


def local_or_demand_service(request: Request) -> None:
    if getattr(request.state, "demand_service_store", None) is None:
        local_replenishments(request)
