"""Contexto compartilhado e rastreável entre coordenador e subagentes."""
import hashlib
import json
import time
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Literal

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.config import Settings
from app.models.database import Database
from app.models.entities import AgentExecution, AgentExecutionEvent, PurchaseCycle, new_id, now
from app.policies.schema import AutonomyLimits, StoreId, StorePolicySchema
from .guardrails import ExecutionCancelled, GuardrailViolation, LimitExceeded, validate_cycle_scope
from .supplier_connector import SupplierConnector

if TYPE_CHECKING:
    from app.application.demand import RestockDemand


@dataclass
class AgentContext:
    db: Database
    settings: Settings
    execution_id: str
    loja_id: StoreId
    autor: str
    policy: StorePolicySchema
    limits: AutonomyLimits
    provider_mode: str
    model: str | None = None
    ciclo_id: str | None = None
    etapa_atual: str = "inicializacao"
    started_at: float = field(default_factory=time.monotonic)
    model_calls: int = 0
    tool_calls: int = 0
    tokens_used: int = 0
    estimated_cost_cents: int = 0
    recovery_attempts: int = 0
    repeat_tracker: dict[str, int] = field(default_factory=dict)
    executed_tools: list[dict[str, Any]] = field(default_factory=list)
    evidences: list[dict[str, Any]] = field(default_factory=list)
    pendencies: list[dict[str, Any]] = field(default_factory=list)
    checkpoint: dict[str, Any] = field(default_factory=dict)
    event_seq: int = 0
    supplier_connector: SupplierConnector | None = None
    verified_inventory_lines: dict[str, dict[str, Any]] = field(default_factory=dict, repr=False)
    verified_restock_demand: "RestockDemand | None" = field(default=None, repr=False)
    active_tool_calls: list[str] = field(default_factory=list)

    def require_cycle(self, session: Session, cycle_id: str) -> PurchaseCycle:
        cycle = validate_cycle_scope(session, self.loja_id, cycle_id, bound_cycle_id=self.ciclo_id)
        if self.ciclo_id is None:
            raise GuardrailViolation("Selecione o ciclo de compra antes de iniciar a execução.")
        return cycle
    def check_not_cancelled(self) -> None:
        with self.db.transaction() as session:
            row = session.get(AgentExecution, self.execution_id)
            if row and row.cancelada:
                raise ExecutionCancelled("Execução cancelada pelo comprador.")

    def remaining_seconds(self) -> float:
        return self.limits.max_duracao_segundos - (time.monotonic() - self.started_at)

    def check_limits(self, *, next_call: Literal["model", "tool"] | None = None) -> None:
        if next_call == "model" and self.model_calls >= self.limits.max_chamadas_modelo:
            raise LimitExceeded(f"Limite de chamadas ao modelo atingido ({self.limits.max_chamadas_modelo}).")
        if next_call == "tool" and self.tool_calls >= self.limits.max_chamadas_ferramentas:
            raise LimitExceeded(f"Limite de ferramentas executadas atingido ({self.limits.max_chamadas_ferramentas}).")
        if self.remaining_seconds() <= 0:
            raise LimitExceeded(f"Limite de duração atingido ({self.limits.max_duracao_segundos}s).")
        if self.tokens_used + (next_call == "model") > self.limits.max_tokens:
            raise LimitExceeded(f"Limite de tokens atingido ({self.limits.max_tokens}).")
        next_paid_call = next_call == "model" and self.provider_mode == "openai"
        if self.estimated_cost_cents + next_paid_call > self.limits.max_custo_centavos:
            raise LimitExceeded(f"Limite de custo estimado atingido (R$ {self.limits.max_custo_centavos / 100:.2f}).")

    def track_tool_call(self, tool_name: str, args: dict[str, Any], result: Any, *, counted: bool = False) -> None:
        if not counted:
            self.check_limits(next_call="tool")
            self.tool_calls += 1
        sig = hashlib.sha256(
            json.dumps([tool_name, args, result], ensure_ascii=False, sort_keys=True, default=str).encode()
        ).hexdigest()
        count = self.repeat_tracker.get(sig, 0) + 1
        self.repeat_tracker[sig] = count
        if count > self.limits.max_repeticoes_sem_progresso:
            raise LimitExceeded(
                f"Repetição sem progresso detectada na ferramenta '{tool_name}' ({count}x)."
            )
        summary = {"ferramenta": tool_name, "argumentos": args, "status": "ok"}
        if isinstance(result, dict) and result.get("erro"):
            summary["status"] = "erro"
            summary["erro"] = str(result["erro"])[:200]
        self.executed_tools.append(summary)

    def add_evidence(self, source: str, detail: str, data: dict[str, Any] | None = None) -> None:
        self.evidences.append({"origem": source, "detalhe": detail, "dados": data or {}})

    def add_pendency(self, kind: str, reason: str, **extra: Any) -> None:
        entry = {"tipo": kind, "motivo": reason, **extra}
        if entry not in self.pendencies:
            self.pendencies.append(entry)

    def record_event(self, session: Session, event_type: str, agent: str, message: str, data: dict[str, Any] | None = None) -> None:
        self.event_seq += 1
        session.add(AgentExecutionEvent(
            id=new_id(),
            execucao_id=self.execution_id,
            sequencia=self.event_seq,
            tipo=event_type,
            agente=agent,
            mensagem=message,
            dados=data or {},
        ))

    def persist_checkpoint(
        self,
        *,
        estado: str | None = None,
        etapa: str | None = None,
        resultado: dict[str, Any] | None = None,
        motivo_interrupcao: str | None = None,
        event_type: str | None = None,
        event_agent: str = "coordenador",
        event_message: str | None = None,
        event_data: dict[str, Any] | None = None,
    ) -> None:
        if etapa:
            self.etapa_atual = etapa
        with self.db.transaction(write=True) as session:
            row = session.get(AgentExecution, self.execution_id)
            if not row:
                return
            may_record_event = event_type and event_message and (not row.cancelada or estado is None)
            if may_record_event:
                self.event_seq = session.scalar(
                    select(AgentExecutionEvent.sequencia)
                    .where(AgentExecutionEvent.execucao_id == self.execution_id)
                    .order_by(AgentExecutionEvent.sequencia.desc())
                    .limit(1)
                ) or 0
            if estado and not row.cancelada:
                row.estado = estado
            row.ciclo_id = self.ciclo_id
            if not row.cancelada:
                row.etapa_atual = self.etapa_atual
            row.ferramentas_executadas = list(self.executed_tools)
            row.evidencias_consultadas = list(self.evidences)
            row.pendencias = list(self.pendencies)
            row.estado_retomada = dict(self.checkpoint)
            row.chamadas_modelo = self.model_calls
            row.chamadas_ferramentas = self.tool_calls
            row.tokens_consumidos = self.tokens_used
            row.custo_estimado_centavos = self.estimated_cost_cents
            row.tentativas_recuperacao = self.recovery_attempts
            row.duracao_ms = int((time.monotonic() - self.started_at) * 1000)
            row.atualizado_em = now()
            if resultado is not None and not row.cancelada:
                row.resultado = resultado
            if motivo_interrupcao is not None and not row.cancelada:
                row.motivo_interrupcao = motivo_interrupcao
            if not row.cancelada and estado in {"concluida", "parcial", "cancelada", "falhou"}:
                row.concluido_em = now()
            if may_record_event and event_type and event_message:
                self.record_event(session, event_type, event_agent, event_message, event_data)
