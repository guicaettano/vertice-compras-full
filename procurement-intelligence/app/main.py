"""Aplicação FastAPI com configuração isolável para servidor e testes."""
import asyncio
import base64
import json
import logging
import re
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import Depends, FastAPI, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from sqlalchemy.exc import IntegrityError

from app.agents.coordinator import ObjectiveClarification
from app.api.agent_routes import router as agent_router
from app.api.demand_service import DemandServiceBoundary
from app.api.dependencies import local_replenishments
from app.api.product_routes import router as product_router
from app.api.purchase_cycle_routes import router as cycle_router
from app.api.quick_purchase_routes import router as quick_purchase_router
from app.api.replenishment_routes import router as replenishment_router
from app.api.quotation_round_routes import router as round_router
from app.api.routes import router
from app.api.stock_replenishment_routes import StockUploadLimit, router as stock_router
from app.application.daily_lists import refresh_all
from app.application.demand_jobs import worker as demand_worker
from app.config import ROOT, Settings
from app.models.database import Database
from app.operations import router as operations_router
from app.planning import router as planning_router
from app.storage.repositories import Conflict, Missing

logger = logging.getLogger(__name__)


def create_app(settings: Settings | None = None) -> FastAPI:
    """Cria a aplicação e deixa a evolução do esquema sob controle do Alembic."""
    config = settings or Settings.from_env()
    db = Database(config)

    @asynccontextmanager
    async def lifespan(_: FastAPI) -> AsyncIterator[None]:
        stop = asyncio.Event()

        async def refresh_daily_lists():
            while not stop.is_set():
                try:
                    await run_in_threadpool(refresh_all, db, config)
                except Exception:
                    logger.exception("Falha na verificação das listas de pedidos.")
                try:
                    await asyncio.wait_for(stop.wait(), timeout=60)
                except TimeoutError:
                    pass

        task = asyncio.create_task(refresh_daily_lists())
        queue = asyncio.create_task(demand_worker(db, config, stop)) if config.demand_service_only else None
        try:
            yield
        finally:
            stop.set()
            await task
            if queue is not None:
                await queue
            db.engine.dispose()

    app = FastAPI(title="Procurement Intelligence", version="1.0.0", lifespan=lifespan)
    app.add_middleware(StockUploadLimit)
    if config.demand_service_only:
        assert config.demand_service_token is not None
        app.add_middleware(DemandServiceBoundary, token=config.demand_service_token.get_secret_value())
    app.state.settings = config
    app.state.database = db
    app.include_router(router)
    app.include_router(product_router)
    app.include_router(quick_purchase_router)
    app.include_router(replenishment_router)
    app.include_router(round_router)
    app.include_router(stock_router)
    app.include_router(operations_router)
    app.include_router(cycle_router)
    app.include_router(planning_router)
    app.include_router(agent_router)
    frontend = ROOT / "app" / "web"
    app.mount("/painel-assets", StaticFiles(directory=frontend / "assets"), name="painel-assets")

    @app.get("/integracoes/erp")
    def erp_configuration() -> dict[str, str] | None:
        """Expõe somente a configuração pública do Supabase do catálogo."""
        url = (config.erp_supabase_url or "").rstrip("/")
        key = config.erp_supabase_public_key or ""
        if not re.fullmatch(r"https://[a-z0-9-]+\.supabase\.co", url):
            return None
        if key.startswith("sb_publishable_"):
            return {"url": url, "public_key": key}
        # A chave legada só pode ser divulgada se declarar a role pública.
        try:
            payload = key.split(".")[1]
            claims = json.loads(base64.urlsafe_b64decode(payload + "=" * (-len(payload) % 4)))
            if isinstance(claims, dict) and claims.get("role") == "anon":
                return {"url": url, "public_key": key}
        except (ValueError, IndexError):
            pass
        return None

    @app.get("/", include_in_schema=False)
    async def home() -> FileResponse:
        """Abre o painel web pelo endereço principal."""
        return FileResponse(frontend / "index.html", media_type="text/html",
                            headers={"Cache-Control": "no-cache"})

    @app.get("/compra-rapida", include_in_schema=False)
    async def quick_purchase_page() -> FileResponse:
        return FileResponse(frontend / "compra-rapida.html", media_type="text/html",
                            headers={"Cache-Control": "no-cache"})

    @app.get("/reposicoes", include_in_schema=False, dependencies=[Depends(local_replenishments)])
    async def replenishment_page() -> FileResponse:
        return FileResponse(frontend / "reposicoes.html", media_type="text/html",
                            headers={"Cache-Control": "no-cache"})

    @app.exception_handler(Missing)
    async def missing(_: Request, error: Missing) -> JSONResponse:
        return JSONResponse({"detail": str(error)}, 404)

    @app.exception_handler(Conflict)
    async def conflict(_: Request, error: Conflict) -> JSONResponse:
        return JSONResponse({"detail": str(error)}, 409)

    @app.exception_handler(ValueError)
    async def invalid(_: Request, error: ValueError) -> JSONResponse:
        return JSONResponse({"detail": str(error)}, 422)

    @app.exception_handler(ObjectiveClarification)
    async def clarify_objective(_: Request, error: ObjectiveClarification) -> JSONResponse:
        return JSONResponse({
            "detail": {"code": "objective_clarification_required", "message": str(error), "issues": error.issues},
        }, 422)

    @app.exception_handler(IntegrityError)
    async def integrity(_: Request, error: IntegrityError) -> JSONResponse:
        logger.info("Conflito de integridade: %s", type(error.orig).__name__)
        return JSONResponse({"detail": "Um identificador ou vínculo existente entrou em conflito."}, 409)

    return app


app = create_app()

