"""Camada de abstração do runtime de agentes (Responses API, Chat Completions, Simulado e Determinístico)."""
import json
import logging
import os
from dataclasses import asdict, dataclass, field
from typing import Any, Callable, Protocol, TypeVar

import httpx
from pydantic import BaseModel, ValidationError

from app.config import OPENAI_MODEL, OPENAI_URL, Settings
from .context import AgentContext
from .guardrails import ExecutionCancelled, GuardrailViolation, LimitExceeded, ensure_tool_allowed

logger = logging.getLogger(__name__)
OutputT = TypeVar("OutputT", bound=BaseModel)


@dataclass
class ToolCallRequest:
    id: str
    name: str
    arguments: Any


@dataclass
class ModelTurn:
    tool_calls: list[ToolCallRequest] = field(default_factory=list)
    final_output: dict[str, Any] | str | None = None
    tokens: int = 0
    cost_cents: int = 0
    continuation: list[dict[str, Any]] = field(default_factory=list, repr=False)
    failure: str | None = None


class ModelProvider(Protocol):
    mode: str
    model_name: str | None

    def next_turn(
        self,
        *,
        agent_id: str,
        instructions: str,
        messages: list[dict[str, Any]],
        tools: list["AgentTool"],
        output_schema: type[BaseModel],
        turn_index: int,
        max_output_tokens: int,
        timeout_seconds: float,
    ) -> ModelTurn: ...


def _strict_schema(model: type[BaseModel]) -> dict[str, Any] | None:
    """Convert closed Pydantic schemas to the OpenAI strict JSON Schema subset."""
    schema = model.model_json_schema()

    def close(node: dict[str, Any]) -> bool:
        node.pop("default", None)
        children = [*node.get("$defs", {}).values(), *node.get("anyOf", [])]
        if "items" in node:
            children.append(node["items"])
        if node.get("type") == "object":
            properties = node.get("properties", {})
            if node.get("additionalProperties") is not False:
                return False
            node["required"] = list(properties)
            children.extend(properties.values())
        return all(close(child) for child in children)

    return schema if close(schema) else None


def _parse_arguments(value: Any) -> Any:
    try:
        return json.loads(value) if isinstance(value, str) else value
    except json.JSONDecodeError:
        return value  # Pydantic rejects malformed calls independently of their siblings.


class ProviderProtocolError(ValueError):
    """Unexpected provider contract, with a message safe for the audit log."""


@dataclass
class AgentTool:
    name: str
    description: str
    args_schema: type[BaseModel]
    handler: Callable[[AgentContext, BaseModel], Any]
    allowed_agents: tuple[str, ...] = ("coordenador", "estoque", "cotacao", "comprador")

    def responses_schema(self) -> dict[str, Any]:
        schema = _strict_schema(self.args_schema)
        return {
            "type": "function",
            "name": self.name,
            "description": self.description,
            "parameters": schema if schema is not None else self.args_schema.model_json_schema(),
            "strict": schema is not None,
        }

    def chat_schema(self) -> dict[str, Any]:
        function = self.responses_schema()
        del function["type"]
        return {
            "type": "function",
            "function": function,
        }

    def execute(self, ctx: AgentContext, raw_args: Any, *, counted: bool = False) -> Any:
        ctx.check_not_cancelled()
        ctx.check_limits(next_call=None if counted else "tool")
        ensure_tool_allowed(self.name, ctx.policy)
        validated = self.args_schema.model_validate_json(json.dumps(raw_args, default=str), strict=True)
        result = self.handler(ctx, validated)
        ctx.track_tool_call(self.name, validated.model_dump(mode="json"), result, counted=counted)
        return result


class OpenAIResponsesProvider:
    """Provedor oficial via OpenAI Responses API com Function Calling e Structured Outputs."""

    mode = "openai"

    def __init__(
        self, url: str, model: str, token: str, *, trust_env: bool = True,
        transport: httpx.BaseTransport | None = None,
    ) -> None:
        self.url = url.rstrip("/")
        self.model_name = model
        self.token = token
        self.trust_env = trust_env
        self.transport = transport

    def next_turn(
        self,
        *,
        agent_id: str,
        instructions: str,
        messages: list[dict[str, Any]],
        tools: list[AgentTool],
        output_schema: type[BaseModel],
        turn_index: int,
        max_output_tokens: int = 4096,
        timeout_seconds: float = 60,
    ) -> ModelTurn:
        schema = _strict_schema(output_schema)
        response_format: dict[str, Any] = {"type": "json_object"}
        if schema is None:
            instructions += "\nResponda em JSON conforme este esquema: " + json.dumps(output_schema.model_json_schema(), ensure_ascii=False)
        else:
            response_format = {"type": "json_schema", "name": output_schema.__name__, "schema": schema, "strict": True}
        if max_output_tokens < 16:
            raise LimitExceeded("Saldo de tokens abaixo do mínimo de uma chamada à Responses API.")
        payload: dict[str, Any] = {
            "model": self.model_name,
            "instructions": instructions,
            "input": messages,
            "tools": [tool.responses_schema() for tool in tools],
            "text": {"format": response_format},
            "max_output_tokens": max_output_tokens,
            "store": False,
            "include": ["reasoning.encrypted_content"],
        }
        if self.url == OPENAI_URL and self.model_name == OPENAI_MODEL:
            payload["reasoning"] = {"effort": "medium"}
        with httpx.Client(transport=self.transport, trust_env=self.trust_env, timeout=min(timeout_seconds, 60)) as client:
            response = client.post(f"{self.url}/responses", headers={"Authorization": f"Bearer {self.token}"}, json=payload)
        response.raise_for_status()
        data = response.json()
        usage = data.get("usage") or {}
        total_tokens = int(usage.get("total_tokens") or (usage.get("input_tokens", 0) + usage.get("output_tokens", 0)))
        turn = ModelTurn(tokens=total_tokens, cost_cents=max(1, total_tokens // 500) if total_tokens else 0)
        if data.get("status") != "completed":
            turn.failure = "O provedor devolveu uma resposta não concluída."
            return turn
        final_text: str | None = data.get("output_text")
        call_ids = set()
        for item in data.get("output", []):
            item_type = item.get("type")
            if item_type == "function_call":
                call_id = item.get("call_id")
                if not isinstance(call_id, str) or not call_id or call_id in call_ids:
                    raise ProviderProtocolError("Identificador de chamada de ferramenta inválido ou repetido.")
                call_ids.add(call_id)
                turn.tool_calls.append(ToolCallRequest(
                    id=call_id,
                    name=item["name"],
                    arguments=_parse_arguments(item.get("arguments")),
                ))
            elif item_type == "reasoning" and item.get("encrypted_content"):
                turn.continuation.append({"type": "reasoning", "id": item["id"], "summary": [], "encrypted_content": item["encrypted_content"]})
            elif item_type == "message":
                for content in item.get("content", []):
                    if content.get("type") == "refusal":
                        return ModelTurn(tokens=turn.tokens, cost_cents=turn.cost_cents, failure="O provedor recusou a solicitação.")
                    if not final_text and content.get("type") == "output_text" and content.get("text"):
                        final_text = content["text"]
        turn.final_output = final_text if not turn.tool_calls else None
        return turn


class ChatCompletionsProvider:
    """Provedor compatível com servidores locais Chat Completions + function calling."""

    mode = "compatible"

    def __init__(self, url: str, model: str, token: str | None = None, *, trust_env: bool = True) -> None:
        self.url = url.rstrip("/")
        self.model_name = model
        self.token = token
        self.trust_env = trust_env

    def next_turn(
        self,
        *,
        agent_id: str,
        instructions: str,
        messages: list[dict[str, Any]],
        tools: list[AgentTool],
        output_schema: type[BaseModel],
        turn_index: int,
        max_output_tokens: int = 4096,
        timeout_seconds: float = 45,
    ) -> ModelTurn:
        schema_text = json.dumps(output_schema.model_json_schema(), ensure_ascii=False)
        chat_messages = [{"role": "system", "content": f"{instructions}\nResponda em JSON conforme o esquema {schema_text}"}]
        for msg in messages:
            if msg.get("type") == "function_call":
                if "tool_calls" not in chat_messages[-1]:
                    chat_messages.append({"role": "assistant", "tool_calls": []})
                chat_messages[-1]["tool_calls"].append({
                    "id": msg["call_id"],
                    "type": "function",
                    "function": {"name": msg["name"], "arguments": msg["arguments"]},
                })
            elif msg.get("type") == "function_call_output":
                chat_messages.append({
                    "role": "tool",
                    "tool_call_id": msg["call_id"],
                    "content": msg["output"],
                })
            else:
                chat_messages.append({"role": msg.get("role", "user"), "content": msg.get("content", "")})
        headers = {"Authorization": f"Bearer {self.token}"} if self.token else {}
        transport = {} if self.trust_env else {"trust_env": False}
        response = httpx.post(
            f"{self.url}/chat/completions",
            timeout=min(timeout_seconds, 45),
            headers=headers,
            json={
                "model": self.model_name,
                "messages": chat_messages,
                "tools": [tool.chat_schema() for tool in tools],
                "response_format": {"type": "json_object"},
                "max_completion_tokens": max_output_tokens,
            },
            **transport,
        )
        response.raise_for_status()
        data = response.json()
        choice = data["choices"][0]
        usage = data.get("usage") or {}
        total_tokens = int(usage.get("total_tokens") or 0)
        if choice.get("finish_reason") not in ("stop", "tool_calls") or choice["message"].get("refusal"):
            return ModelTurn(tokens=total_tokens, failure="O provedor compatível devolveu uma resposta incompleta ou recusada.")
        message = choice["message"]
        tool_calls = []
        for tc in message.get("tool_calls") or []:
            fn = tc["function"]
            tool_calls.append(ToolCallRequest(
                id=tc["id"],
                name=fn["name"],
                arguments=_parse_arguments(fn.get("arguments")),
            ))
        return ModelTurn(
            tool_calls=tool_calls,
            final_output=message.get("content") if not tool_calls else None,
            tokens=total_tokens,
            cost_cents=0,
        )


class SimulatedProvider:
    """Provedor determinístico controlado por função para testes automatizados sem custo de API."""

    mode = "simulado"

    def __init__(
        self,
        handler: Callable[[str, list[dict[str, Any]], list[AgentTool], type[BaseModel], int], ModelTurn],
        model_name: str = "simulador-vertice-v1",
    ) -> None:
        self._handler = handler
        self.model_name = model_name

    def next_turn(
        self,
        *,
        agent_id: str,
        instructions: str,
        messages: list[dict[str, Any]],
        tools: list[AgentTool],
        output_schema: type[BaseModel],
        turn_index: int,
        max_output_tokens: int = 4096,
        timeout_seconds: float = 60,
    ) -> ModelTurn:
        return self._handler(agent_id, messages, tools, output_schema, turn_index)


class DeterministicProvider:
    """Marcador explícito para execução determinística quando IA não estiver configurada ou disponível."""

    mode = "deterministico"
    model_name = None

    def next_turn(self, **kwargs: Any) -> ModelTurn:
        raise RuntimeError("DeterministicProvider não executa chamadas de LLM.")


def resolve_provider(settings: Settings, override: ModelProvider | None = None) -> ModelProvider:
    if override is not None:
        return override
    mode = settings.llm_provider
    if mode == "deterministico":
        return DeterministicProvider()
    url = settings.llm_url.rstrip("/") if settings.llm_url else None
    model = settings.llm_model
    token = os.getenv("PROCUREMENT_LLM_API_KEY", "").strip()
    if mode == "openai" or (mode == "auto" and url == OPENAI_URL):
        token = token or os.getenv("OPENAI_API_KEY", "").strip()
        if token:
            return OpenAIResponsesProvider(OPENAI_URL, model or OPENAI_MODEL, token)
    elif url and url != OPENAI_URL and model:
        return ChatCompletionsProvider(url, model, token or None)
    return DeterministicProvider()


def _is_transient(error: Exception) -> bool:
    if isinstance(error, httpx.HTTPStatusError):
        return error.response.status_code in {408, 409, 429} or error.response.status_code >= 500
    return isinstance(error, httpx.TransportError)


def _run_tool(ctx: AgentContext, tool: AgentTool | None, call: ToolCallRequest) -> Any:
    ctx.check_not_cancelled()
    ctx.check_limits(next_call="tool")
    ctx.tool_calls += 1
    if tool is None:
        output = {"erro": "Ferramenta não autorizada para este agente.", "codigo": "ferramenta_nao_autorizada"}
    else:
        ctx.active_tool_calls.append(call.id)
        try:
            return tool.execute(ctx, call.arguments, counted=True)
        except (GuardrailViolation, LimitExceeded, ExecutionCancelled):
            raise
        except ValidationError:
            output = {"erro": "Argumentos da ferramenta fora do contrato.", "codigo": "argumentos_invalidos"}
        except Exception as error:
            logger.warning("Erro na ferramenta %s: %s", call.name, type(error).__name__)
            output = {
                "erro": "Falha na execução da ferramenta.",
                "codigo": "falha_ferramenta",
                "transitoria": _is_transient(error),
            }
        finally:
            ctx.active_tool_calls.pop()
    ctx.track_tool_call(call.name, {}, output, counted=True)
    return output


class AgentRunner:
    """Loop com seleção dinâmica, orçamento de execução e histórico por agente."""

    def __init__(self, provider: ModelProvider) -> None:
        self.provider = provider

    @staticmethod
    def _recover(ctx: AgentContext, agent_id: str, message: str) -> None:
        ctx.recovery_attempts += 1
        if ctx.recovery_attempts > ctx.limits.max_tentativas_recuperacao:
            raise LimitExceeded(message)
        ctx.persist_checkpoint(
            etapa=f"{agent_id}:recuperacao",
            event_type="erro",
            event_agent=agent_id,
            event_message=f"Tentativa {ctx.recovery_attempts} de recuperação. {message}",
        )

    def run(
        self,
        *,
        ctx: AgentContext,
        agent_id: str,
        instructions: str,
        prompt: str,
        tools: list[AgentTool],
        output_schema: type[OutputT],
        initial_messages: list[dict[str, Any]] | None = None,
    ) -> OutputT:
        tool_map = {tool.name: tool for tool in tools if agent_id in tool.allowed_agents}
        run_key = json.dumps([agent_id, *ctx.active_tool_calls])
        saved = ctx.checkpoint.setdefault("agentes_runtime", {}).setdefault(run_key, {})
        if "resultado" in saved:
            ctx.check_not_cancelled()
            return output_schema.model_validate(saved["resultado"])

        messages = list(saved.get("mensagens") or initial_messages or [{"role": "user", "content": prompt}])
        pending = [ToolCallRequest(**call) for call in saved.get("chamadas_pendentes", [])]
        turn_index = saved.get("ultimo_turno", 0)

        def save_progress() -> None:
            saved["mensagens"] = [message for message in messages if message.get("type") != "reasoning"]
            saved["chamadas_pendentes"] = [asdict(call) for call in pending]
            saved["ultimo_turno"] = turn_index

        while True:
            ctx.check_not_cancelled()
            if pending:
                call = pending[0]
                output = _run_tool(ctx, tool_map.get(call.name), call)
                pending.pop(0)
                messages.append({
                    "type": "function_call_output",
                    "call_id": call.id,
                    "output": json.dumps(output, ensure_ascii=False, default=str),
                })
                save_progress()
                ctx.persist_checkpoint(
                    etapa=f"{agent_id}:{call.name}",
                    event_type="ferramenta",
                    event_agent=agent_id,
                    event_message=f"Ferramenta {call.name} processada.",
                    event_data={"ferramenta": call.name, "status": "erro" if isinstance(output, dict) and output.get("erro") else "ok"},
                )
                continue

            ctx.check_limits(next_call="model")
            turn_index += 1
            ctx.model_calls += 1
            try:
                turn = self.provider.next_turn(
                    agent_id=agent_id,
                    instructions=instructions,
                    messages=messages,
                    tools=list(tool_map.values()),
                    output_schema=output_schema,
                    turn_index=turn_index,
                    max_output_tokens=ctx.limits.max_tokens - ctx.tokens_used,
                    timeout_seconds=max(0.001, ctx.remaining_seconds()),
                )
            except httpx.HTTPError as error:
                if not _is_transient(error):
                    raise ProviderProtocolError("O provedor de IA rejeitou a requisição.") from None
                save_progress()
                self._recover(ctx, agent_id, "Falha transitória de comunicação com o provedor de IA.")
                continue
            except (json.JSONDecodeError, KeyError, TypeError, AttributeError, IndexError, ProviderProtocolError):
                save_progress()
                self._recover(ctx, agent_id, "Resposta inválida recebida do provedor de IA.")
                continue

            ctx.tokens_used += turn.tokens
            ctx.estimated_cost_cents += turn.cost_cents
            ctx.check_not_cancelled()
            ctx.check_limits()
            if turn.failure:
                raise ProviderProtocolError(turn.failure)
            if turn.tool_calls:
                seen = {message["call_id"] for message in messages if message.get("type") == "function_call"}
                call_ids = [call.id for call in turn.tool_calls]
                if not all(call_ids) or len(set(call_ids)) != len(call_ids) or seen.intersection(call_ids):
                    save_progress()
                    self._recover(ctx, agent_id, "Identificadores de ferramentas duplicados ou ausentes.")
                    continue
                messages.extend(turn.continuation)
                for call in turn.tool_calls:
                    messages.append({
                        "type": "function_call",
                        "call_id": call.id,
                        "name": call.name,
                        "arguments": json.dumps(call.arguments, ensure_ascii=False),
                    })
                pending.extend(turn.tool_calls)
                save_progress()
                ctx.persist_checkpoint()
                continue

            try:
                if turn.final_output is None:
                    raise ProviderProtocolError("O modelo não devolveu a saída estruturada.")
                if isinstance(turn.final_output, str):
                    parsed = output_schema.model_validate_json(turn.final_output)
                else:
                    parsed = output_schema.model_validate(turn.final_output)
            except (ValidationError, ProviderProtocolError):
                messages.append({"role": "user", "content": "Retorne um objeto JSON válido conforme o esquema informado."})
                save_progress()
                self._recover(ctx, agent_id, "O modelo não devolveu uma saída válida conforme o esquema.")
                continue

            save_progress()
            saved["resultado"] = parsed.model_dump(mode="json")
            ctx.persist_checkpoint()
            return parsed
