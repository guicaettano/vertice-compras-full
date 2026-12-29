"""Fila local para leituras recebidas de uma sincronização. Nunca aprova pedidos."""
import argparse
import csv
import hashlib
import io
import json
import logging
import time
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Response
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import JSON, String, select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Mapped, mapped_column

from app.api.dependencies import database, local_replenishments
from app.config import Settings
from app.models.database import Database
from app.models.entities import AgentExecution, AgentExecutionEvent, Base, PurchaseCycle, Replenishment
from app.replenishment import ENTREGUE
from app.workflows.purchase_cycle import CycleInput, create_cycle, current, line_state
from app.api.stock_replenishment_routes import erp_stock
from app.agents.coordinator import serialize_execution

router = APIRouter(prefix="/api/compras/v1", dependencies=[Depends(local_replenishments)],
                   tags=["Execuções de compras"])
Store = Literal["rr-motos", "rr-autopecas"]
logger = logging.getLogger(__name__)


class Run(Base):
    __tablename__ = "agent_runs"
    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    state: Mapped[str] = mapped_column(String(20))
    store: Mapped[str] = mapped_column(String(50))
    content: Mapped[dict] = mapped_column(JSON)
    attempts: Mapped[int]
    lease: Mapped[float]
    updated: Mapped[float]
    result: Mapped[dict | None] = mapped_column(JSON)

    def public(self):
        return dict(id=self.id, loja=self.store, estado=self.state, tentativas=self.attempts,
                    atualizado_em=self.updated, posse_ate=self.lease, resultado=self.result)


class Trigger(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    sincronizacao: str = Field(min_length=1, max_length=128)
    leitura: CycleInput


@router.post("/sincronizacoes", status_code=202)
def enqueue(body: Trigger, db: Database = Depends(database)):
    data = body.model_dump(mode="json")
    store = body.leitura.loja_id
    key = json.dumps([store, body.sincronizacao, body.leitura.politica_versao])
    identifier = hashlib.sha256(key.encode()).hexdigest()
    with db.transaction(write=True) as session:
        old = session.get(Run, identifier)
        if old:
            if old.content != data:
                raise HTTPException(409, "A sincronização já possui outra leitura.")
            return old.public()
        if session.get(Run, "pause-" + store):
            raise HTTPException(409, "Leituras pausadas para esta loja.")
        run = Run(id=identifier, state="pendente", store=store, content=data,
                  attempts=0, lease=0, updated=time.time())
        session.add(run)
        return run.public()


@router.put("/sincronizacoes/{loja}/pausa")
def pause(loja: Store, ativa: bool, db: Database = Depends(database)):
    with db.transaction(write=True) as session:
        key = "pause-" + loja
        flag = session.get(Run, key)
        if ativa and not flag:
            session.add(Run(id=key, state="pausa", store=loja, content={}, attempts=0,
                            lease=0, updated=time.time()))
        elif not ativa and flag:
            session.delete(flag)
    return {"loja": loja, "pausa": ativa}


@router.get("/execucoes/{identifier}")
def status(identifier: str, db: Database = Depends(database)):
    with db.transaction() as session:
        run = session.get(Run, identifier)
        if run:
            return run.public()
        agent_exec = session.get(AgentExecution, identifier)
        if agent_exec:
            events = list(session.scalars(
                select(AgentExecutionEvent)
                .where(AgentExecutionEvent.execucao_id == agent_exec.id)
                .order_by(AgentExecutionEvent.sequencia)
            ))
            return serialize_execution(agent_exec, events)
        raise HTTPException(404, "Execução não encontrada.")


@router.get("/execucoes")
def monitor(loja: Store, db: Database = Depends(database)):
    with db.transaction() as session:
        rows = select(Run).where(Run.store == loja).order_by(Run.updated.desc()).limit(100)
        return [run.public() for run in session.scalars(rows)]


def claim(db: Database):
    with db.transaction(write=True) as session:
        now = time.time()
        paused = select(Run.store).where(Run.state == "pausa")
        query = select(Run).where(Run.store.not_in(paused), Run.lease <= now,
                                  Run.state.in_(["pendente", "executando"])).order_by(Run.updated)
        run = session.scalar(query.limit(1))
        if not run:
            return None
        run.state = "executando"
        run.attempts += 1
        run.lease = now + 120
        run.updated = now
        return run.id, run.attempts, run.content


def outstanding(session, payload):
    wanted = {line.sku: line_state(line)["quantidade"] for line in payload.linhas}
    query = select(PurchaseCycle).outerjoin(Replenishment, Replenishment.id == PurchaseCycle.reposicao_id)
    query = query.where(PurchaseCycle.loja_id == payload.loja_id,
                        (PurchaseCycle.reposicao_id.is_(None)) | (Replenishment.status != ENTREGUE))
    for cycle in session.scalars(query):
        for line in current(session, cycle)["linhas"]:
            sku = line["sku"]
            if wanted.get(sku) and line["quantidade"]:
                yield {"ciclo_id": cycle.id, "sku": sku, "atual": line["quantidade"], "nova": wanted[sku]}


def finish(db: Database, identifier: str, attempt: int, payload: CycleInput | None):
    with db.transaction(write=True) as session:
        run = session.get(Run, identifier)
        if not run or run.state != "executando" or run.attempts != attempt or run.lease <= time.time():
            return
        if payload is None:
            run.state = "falhou" if attempt >= 3 else "pendente"
            run.result = {"erro": "Falha ao preparar ciclo. Confira a leitura e a política."}
            run.lease = 0 if attempt >= 3 else time.time() + 30 * attempt
        else:
            conflicts = list(outstanding(session, payload))
            if conflicts:
                run.state, run.result = "revisao", {"sobreposicoes": conflicts}
            else:
                cycle = create_cycle(session, payload, identifier)
                run.state, run.result = "concluida", {"ciclo_id": cycle.id}
            run.lease = 0
        run.updated = time.time()


def process_one(db: Database):
    task = claim(db)
    if task is None:
        return False
    identifier, attempt, data = task
    try:
        finish(db, identifier, attempt, Trigger.model_validate(data).leitura)
    except Exception:
        # A criação e o recibo foram revertidos na mesma transação.
        logger.warning("Falha ao processar execução %s (tentativa %d).", identifier, attempt)
        finish(db, identifier, attempt, None)
    return True


def capture(db, settings, store):
    """Somente leitura. Um lote parcial ou antigo não vira uma compra recorrente."""
    with db.transaction() as session:
        if session.get(Run, "pause-" + store):
            return "pausa"
    export = erp_stock(store, settings, Response())
    source = export["origem"]
    batch = source["calculated_at"]
    if (export["avisos"] or not batch or source["loja"] != store
            or not source["exportadas"] or source["exportadas"] != source["recomendacoes"]):
        return "revisao"
    lines = []
    for row in csv.DictReader(io.StringIO(export["csv"]), delimiter=";"):
        lines.append(dict(sku=row["sku"], unidade=row["unidade"], descricao=row["descricao"],
                          saldo=int(row["estoque_atual"]), alvo=int(row["estoque_alvo"]),
                          custo_referencia=row["custo_referencia"] or None,
                          origem=" / ".join(row[k] for k in ("erp_provider", "erp_external_id",
                                                            "calculado_em", "sincronizado_em"))))
    if len(lines) != source["exportadas"]:
        return "revisao"
    reading = CycleInput(loja_id=store, autor="Leitura recorrente", modo="erp", linhas=lines)
    return enqueue(Trigger(sincronizacao=batch, leitura=reading), db)["estado"]


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--once", action="store_true")
    parser.add_argument("--erp", action="append", choices=["rr-motos", "rr-autopecas"], default=[])
    args = parser.parse_args()
    settings = Settings.from_env()
    database_instance = Database(settings)
    next_capture = 0
    while True:
        if time.monotonic() >= next_capture:
            for store in args.erp:
                try:
                    print(store, capture(database_instance, settings, store), flush=True)
                except Exception:
                    print(store, "Falha de leitura. Confira a fonte e o lote.", flush=True)
            next_capture = time.monotonic() + 900
        try:
            worked = process_one(database_instance)
        except SQLAlchemyError:
            if args.once:
                raise
            logger.warning("Base da fila indisponível. Nova tentativa em 3 segundos.")
            worked = False
        if args.once:
            break
        if not worked:
            time.sleep(3)
