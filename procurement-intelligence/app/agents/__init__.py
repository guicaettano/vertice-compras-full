"""Plataforma multiagente do Vértice Compras."""
from .coordinator import cancel_execution, execute_agent, parse_objective, resume_execution, serialize_execution
from .guardrails import ExecutionCancelled, GuardrailViolation, LimitExceeded
from .runtime import AgentRunner, AgentTool, DeterministicProvider, ModelTurn, SimulatedProvider, ToolCallRequest

__all__ = [
    "AgentRunner",
    "AgentTool",
    "DeterministicProvider",
    "ExecutionCancelled",
    "GuardrailViolation",
    "LimitExceeded",
    "ModelTurn",
    "SimulatedProvider",
    "ToolCallRequest",
    "cancel_execution",
    "execute_agent",
    "parse_objective",
    "resume_execution",
    "serialize_execution",
]
