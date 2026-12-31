"""LLM clients, behind one interface.

Ollama is the default: the model runs locally, so telemetry and runbook text
never leave the machine, and an investigation costs compute rather than money.
That matters for this project -- the evaluation plan measures cost per
investigation, and a local model makes the token count the honest unit.

`ScriptedClient` replays a fixed sequence of replies. Every test of the
investigation loop uses it, so the loop's behaviour is tested deterministically
and offline rather than against a model that answers differently each run.

The tool-call surface is normalized here, not in the loop: an `LLMReply`
carries either text or tool calls, plus token counts, whatever the backend.
"""
from __future__ import annotations

import json
import logging
import os
from dataclasses import dataclass, field
from typing import Any, Protocol, Sequence

import httpx

log = logging.getLogger("mamscn.agent.llm")

DEFAULT_OLLAMA_HOST = os.getenv("OLLAMA_HOST", "http://localhost:11434")
DEFAULT_MODEL = os.getenv("OLLAMA_MODEL", "llama3.2:3b")
DEFAULT_TIMEOUT = float(os.getenv("OLLAMA_TIMEOUT_SECONDS", "120"))


@dataclass
class ToolCall:
    name: str
    arguments: dict[str, Any]
    call_id: str | None = None


@dataclass
class LLMReply:
    text: str = ""
    tool_calls: list[ToolCall] = field(default_factory=list)
    input_tokens: int = 0
    output_tokens: int = 0
    duration_ms: float = 0.0
    model: str = ""
    raw: dict[str, Any] = field(default_factory=dict)

    @property
    def total_tokens(self) -> int:
        return self.input_tokens + self.output_tokens

    @property
    def wants_tools(self) -> bool:
        return bool(self.tool_calls)


class LLMError(RuntimeError):
    """The model could not be reached or answered unusably."""


class LLMClient(Protocol):
    name: str

    def chat(
        self,
        messages: Sequence[dict[str, Any]],
        tools: Sequence[dict[str, Any]] | None = None,
        response_schema: dict[str, Any] | None = None,
    ) -> LLMReply: ...


# ------------------------------------------------------------------ ollama
class OllamaClient:
    """Chat against a local Ollama server.

    Tool calling on small local models is unreliable in a specific way: the
    model names a tool that does not exist, or passes arguments that do not
    match the schema. That is handled in the loop (the call is refused and the
    refusal is given back to the model), not hidden here -- silently repairing
    a malformed call would let a wrong investigation look like a clean one.
    """

    def __init__(
        self,
        model: str = DEFAULT_MODEL,
        host: str = DEFAULT_OLLAMA_HOST,
        timeout: float = DEFAULT_TIMEOUT,
        temperature: float = 0.0,
        num_ctx: int = 8192,
    ) -> None:
        self.model = model
        self.host = host.rstrip("/")
        self.name = f"ollama:{model}"
        self._timeout = timeout
        self._options = {"temperature": temperature, "num_ctx": num_ctx}

    # -------------------------------------------------------------- health
    def available_models(self) -> list[dict[str, Any]]:
        try:
            response = httpx.get(f"{self.host}/api/tags", timeout=10)
            response.raise_for_status()
        except httpx.HTTPError as exc:
            raise LLMError(f"Ollama unreachable at {self.host}: {exc}") from exc
        return response.json().get("models", [])

    def check_ready(self) -> None:
        """Fail early and clearly, before an investigation is half-written."""
        models = self.available_models()
        names = {m.get("name") for m in models}
        if self.model not in names:
            raise LLMError(
                f"model {self.model!r} is not pulled; available: "
                f"{sorted(n for n in names if n)}. Run: ollama pull {self.model}"
            )
        entry = next(m for m in models if m.get("name") == self.model)
        if "tools" not in (entry.get("capabilities") or []):
            raise LLMError(
                f"model {self.model!r} does not advertise tool calling; "
                "an investigation cannot gather evidence without it"
            )

    # ---------------------------------------------------------------- chat
    def chat(
        self,
        messages: Sequence[dict[str, Any]],
        tools: Sequence[dict[str, Any]] | None = None,
        response_schema: dict[str, Any] | None = None,
    ) -> LLMReply:
        payload: dict[str, Any] = {
            "model": self.model,
            "messages": list(messages),
            "stream": False,
            "options": dict(self._options),
        }
        if tools:
            payload["tools"] = list(tools)
        if response_schema:
            # Ollama constrains generation to the schema, which is the only
            # reliable way to get a parseable report out of a small model.
            payload["format"] = response_schema

        try:
            response = httpx.post(
                f"{self.host}/api/chat", json=payload, timeout=self._timeout
            )
            response.raise_for_status()
            body = response.json()
        except httpx.TimeoutException as exc:
            raise LLMError(
                f"Ollama timed out after {self._timeout}s; raise "
                "OLLAMA_TIMEOUT_SECONDS or use a smaller context"
            ) from exc
        except httpx.HTTPError as exc:
            raise LLMError(f"Ollama request failed: {exc}") from exc
        except json.JSONDecodeError as exc:
            raise LLMError("Ollama returned a non-JSON body") from exc

        message = body.get("message") or {}
        return LLMReply(
            text=message.get("content") or "",
            tool_calls=_parse_tool_calls(message.get("tool_calls") or []),
            input_tokens=int(body.get("prompt_eval_count") or 0),
            output_tokens=int(body.get("eval_count") or 0),
            duration_ms=float(body.get("total_duration") or 0) / 1e6,
            model=body.get("model") or self.model,
            raw=body,
        )


def _parse_tool_calls(entries: list[dict[str, Any]]) -> list[ToolCall]:
    calls: list[ToolCall] = []
    for index, entry in enumerate(entries):
        function = entry.get("function") or {}
        arguments = function.get("arguments")
        if isinstance(arguments, str):
            # Some builds return the arguments as a JSON string. A string that
            # will not parse is left as an empty dict; the loop then refuses
            # the call with a schema error, which is the right outcome.
            try:
                arguments = json.loads(arguments)
            except json.JSONDecodeError:
                log.warning("tool call arguments were not valid JSON: %r", arguments)
                arguments = {}
        if not isinstance(arguments, dict):
            arguments = {}
        calls.append(ToolCall(
            name=str(function.get("name") or ""),
            arguments=arguments,
            call_id=entry.get("id") or f"call_{index}",
        ))
    return calls


# ---------------------------------------------------------------- scripted
class ScriptedClient:
    """Replays prepared replies. For tests, and for a dry run with no model."""

    name = "scripted"

    def __init__(self, replies: Sequence[LLMReply]) -> None:
        self._replies = list(replies)
        self.calls: list[dict[str, Any]] = []

    def chat(
        self,
        messages: Sequence[dict[str, Any]],
        tools: Sequence[dict[str, Any]] | None = None,
        response_schema: dict[str, Any] | None = None,
    ) -> LLMReply:
        self.calls.append({
            "messages": list(messages),
            "tools": [t["function"]["name"] for t in (tools or [])],
            "schema": bool(response_schema),
        })
        if not self._replies:
            raise LLMError("ScriptedClient ran out of replies")
        return self._replies.pop(0)


def get_client(backend: str | None = None, model: str | None = None) -> LLMClient:
    backend = (backend or os.getenv("LLM_BACKEND") or "ollama").lower()
    if backend == "ollama":
        return OllamaClient(model=model or DEFAULT_MODEL)
    raise ValueError(
        f"unknown LLM_BACKEND {backend!r}; only 'ollama' is wired up. "
        "Add a client in mamscn/agent/llm.py to use another provider."
    )
