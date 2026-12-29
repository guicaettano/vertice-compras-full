"""Fila durável de análises hospedadas, com retomada após queda do worker."""
import asyncio
import logging
from datetime import timedelta
from math import ceil

from sqlalchemy import and_, func, or_, select
from starlette.concurrency import run_in_threadpool

from app.application.demand import AnalyzeDemandInput, demand_request_checksum
from app.application.demand_commands import run_analysis
from app.catalog.stock_erp import ERPUnavailable
from app.models.entities import DemandJob, new_id, now
from app.storage.repositories import Conflict, Missing
from app.workflows.purchase_cycle import digest

logger = logging.getLogger(__name__)
LEASE_DURATION = timedelta(minutes=3)
HEARTBEAT_SECONDS = 30
RESULT_PAGE_SIZE = 250
ACTIVE_STATES = ("pendente", "executando")
MAX_ACTIVE_JOBS = 8


def submit(db, payload: AnalyzeDemandInput, idempotency_key: str) -> dict:
    key = digest([payload.loja_id, payload.autor, idempotency_key])
    checksum = demand_request_checksum(payload)
    # Database.transaction serializa admissão e gravação também entre processos.
    with db.transaction(write=True) as session:
        job = session.scalar(select(DemandJob).where(DemandJob.chave == key))
        if job is None:
            active = session.scalar(select(DemandJob.id).where(
                DemandJob.loja_id == payload.loja_id, DemandJob.autor == payload.autor,
                DemandJob.status.in_(ACTIVE_STATES),
            ).limit(1))
            if active is not None:
                raise Conflict("Já existe uma análise em andamento para este operador e loja.")
            count = session.scalar(select(func.count()).select_from(DemandJob).where(
                DemandJob.status.in_(ACTIVE_STATES),
            ))
            if count >= MAX_ACTIVE_JOBS:
                raise Conflict("A fila de análises de demanda está cheia. Tente novamente em instantes.")
            job = DemandJob(
                id=new_id(), loja_id=payload.loja_id, autor=payload.autor, chave=key, checksum=checksum,
                parametros=payload.model_dump(mode="json", exclude_unset=True), status="pendente",
            )
            session.add(job)
        elif job.checksum != checksum:
            raise Conflict("A chave identifica outra análise nesta loja.")
        return {"id": job.id, "status": job.status}


def latest(db, store: str, actor: str) -> dict | None:
    with db.transaction() as session:
        row = session.execute(select(DemandJob.id, DemandJob.status).where(
            DemandJob.loja_id == store, DemandJob.autor == actor,
        ).order_by(DemandJob.criado_em.desc(), DemandJob.id.desc()).limit(1)).first()
        return {"id": row.id, "status": row.status} if row else None


def status(db, job_id: str, store: str, actor: str, page: int = 1) -> dict:
    with db.transaction() as session:
        job = session.scalar(select(DemandJob).where(
            DemandJob.id == job_id, DemandJob.loja_id == store, DemandJob.autor == actor,
        ))
        if job is None:
            raise Missing("Análise de demanda não encontrada.")
        response = {"id": job.id, "status": job.status}
        if job.status == "falhou":
            response["detail"] = job.erro
        if job.status == "concluida":
            result = job.resultado
            assert result is not None
            lines = result["linhas"]
            pages = max(1, ceil(len(lines) / RESULT_PAGE_SIZE))
            if page > pages:
                raise Missing("Página da análise de demanda não encontrada.")
            start = (page - 1) * RESULT_PAGE_SIZE
            response.update(
                resultado={**result, "linhas": lines[start:start + RESULT_PAGE_SIZE]},
                pagina=page, total_paginas=pages, total_linhas=len(lines),
            )
        return response


def claim(db) -> DemandJob | None:
    with db.transaction(write=True) as session:
        timestamp = now()
        job = session.scalar(select(DemandJob).where(or_(
            DemandJob.status == "pendente",
            and_(DemandJob.status == "executando", DemandJob.lease_ate <= timestamp),
        )).order_by(DemandJob.criado_em, DemandJob.id).limit(1))
        if job is not None:
            job.status = "executando"
            job.lease = new_id()
            job.lease_ate = timestamp + LEASE_DURATION
        return job


def leased_job(session, job: DemandJob) -> DemandJob | None:
    return session.scalar(select(DemandJob).where(
        DemandJob.id == job.id, DemandJob.status == "executando",
        DemandJob.lease == job.lease, DemandJob.lease_ate > now(),
    ))


def renew(db, job: DemandJob) -> None:
    with db.transaction(write=True) as session:
        current = leased_job(session, job)
        if current is not None:
            current.lease_ate = now() + LEASE_DURATION


def finish(db, job: DemandJob, *, result: dict | None = None, error: str | None = None) -> None:
    with db.transaction(write=True) as session:
        current = leased_job(session, job)
        if current is not None:
            set_outcome(current, result=result, error=error)


def set_outcome(current: DemandJob, *, result: dict | None = None, error: str | None = None) -> None:
    if (result is None) == (error is None):
        raise ValueError("Informe somente o resultado ou o erro da análise.")
    current.status = "falhou" if error is not None else "concluida"
    current.resultado = result
    current.erro = error
    current.lease = None
    current.lease_ate = None


def execute(db, settings, job: DemandJob) -> None:
    def check_lease(session):
        # A transação de gravação mantém o mesmo lock usado na troca do lease.
        current = leased_job(session, job)
        if current is None:
            raise Conflict("A execução da análise perdeu sua reserva de processamento.")
        return current

    def complete(session, result):
        set_outcome(check_lease(session), result=result)

    try:
        payload = AnalyzeDemandInput.model_validate(job.parametros)
        run_analysis(payload, db, settings, f"demand-service-{job.id}",
                     before_write=check_lease, on_result=complete)
    except (ERPUnavailable, Conflict, ValueError) as error:
        finish(db, job, error=str(error))
    except Exception:
        logger.exception("Falha ao executar análise hospedada %s.", job.id)
        finish(db, job, error="Não foi possível executar a análise.")


async def worker(db, settings, stop: asyncio.Event) -> None:
    while not stop.is_set():
        try:
            job = await run_in_threadpool(claim, db)
            if job is not None:
                execution = asyncio.create_task(run_in_threadpool(execute, db, settings, job))
                try:
                    while not execution.done():
                        done, _ = await asyncio.wait({execution}, timeout=HEARTBEAT_SECONDS)
                        if not done:
                            await run_in_threadpool(renew, db, job)
                finally:
                    await execution
                continue
        except Exception:
            logger.exception("Falha na fila de análise de demanda.")
        try:
            await asyncio.wait_for(stop.wait(), timeout=1)
        except TimeoutError:
            pass
