"""Azure OpenAI backend (e.g. gpt-5.3-codex on Azure AI Foundry).

Reads AZURE_OPENAI_ENDPOINT / AZURE_OPENAI_API_KEY / AZURE_OPENAI_DEPLOYMENT /
AZURE_OPENAI_API_VERSION and calls the configured deployment via the official
`openai` SDK's AzureOpenAI client.

Messages come in OpenAI shape (which is the runtime's normalized shape), so
no input translation is needed. Tool definitions, if provided in Claude
shape, are translated to OpenAI's function-tool shape. Output is normalized
back to the runtime's response dict.
"""

from __future__ import annotations

import asyncio
import json
import os
import random
from typing import Any

import structlog
from openai import AzureOpenAI

from .base import LLMBackend
from .trace import trace_call

logger = structlog.get_logger()


def _translate_tools(tools: list[dict] | None) -> list[dict] | None:
    """Accept tools in either Claude shape or OpenAI shape; emit OpenAI shape.

    Claude:  {"name": ..., "description": ..., "input_schema": {...}}
    OpenAI:  {"type": "function",
              "function": {"name": ..., "description": ..., "parameters": {...}}}
    """
    if not tools:
        return None
    out: list[dict] = []
    for t in tools:
        if t.get("type") == "function" and "function" in t:
            out.append(t)  # already OpenAI shape
            continue
        # Treat as Claude shape — wrap.
        out.append(
            {
                "type": "function",
                "function": {
                    "name": t["name"],
                    "description": t.get("description", ""),
                    "parameters": t.get("input_schema", {"type": "object", "properties": {}}),
                },
            }
        )
    return out


class AzureOpenAIBackend(LLMBackend):
    """Calls an Azure OpenAI deployment (e.g. gpt-5.3-codex on Foundry)."""

    name = "azure_openai"
    _legacy_implicit_models = frozenset({"gpt-4o"})
    _max_attempts = 4
    _backoff_base_seconds = 1.0
    _backoff_max_seconds = 8.0
    _jitter_max_seconds = 0.5

    def __init__(
        self,
        endpoint: str | None = None,
        api_key: str | None = None,
        deployment: str | None = None,
        api_version: str | None = None,
    ):
        self.endpoint = endpoint or os.environ.get("AZURE_OPENAI_ENDPOINT")
        self.api_key = api_key or os.environ.get("AZURE_OPENAI_API_KEY")
        self.deployment = deployment or os.environ.get("AZURE_OPENAI_DEPLOYMENT")
        self.api_version = api_version or os.environ.get(
            "AZURE_OPENAI_API_VERSION", "2024-10-21"
        )

        missing = [
            n
            for n, v in [
                ("AZURE_OPENAI_ENDPOINT", self.endpoint),
                ("AZURE_OPENAI_API_KEY", self.api_key),
                ("AZURE_OPENAI_DEPLOYMENT", self.deployment),
            ]
            if not v
        ]
        if missing:
            raise ValueError(
                f"AzureOpenAIBackend requires: {', '.join(missing)}. "
                "Set them in your environment or pass them to the constructor."
            )

        self._client = AzureOpenAI(
            api_key=self.api_key,
            azure_endpoint=self.endpoint,
            api_version=self.api_version,
            # Keep retries observable and bounded in this backend rather than
            # multiplying them by the SDK's own default retry policy.
            max_retries=0,
        )
        self.log = logger.bind(component="backend", provider=self.name)

    def _resolve_deployment(self, model: str | None) -> str:
        """Resolve an explicit pin without allowing legacy defaults to win.

        Discovery agents historically pass ``gpt-4o`` when no model is
        configured. Its provenance is lost before it reaches this backend, so
        that known compatibility fallback defers to ``self.deployment``. Other
        GPT deployment names are explicit agent pins and remain supported.
        """
        if model and model.startswith("gpt-") and model not in self._legacy_implicit_models:
            return model
        return self.deployment

    @staticmethod
    def _status_code(exc: Exception) -> int | None:
        status_code = getattr(exc, "status_code", None)
        return status_code if isinstance(status_code, int) else None

    @classmethod
    def _is_retryable(cls, exc: Exception) -> bool:
        status_code = cls._status_code(exc)
        return status_code == 429 or (status_code is not None and 500 <= status_code < 600)

    def _retry_delay(self, attempt: int) -> float:
        exponential = min(
            self._backoff_max_seconds,
            self._backoff_base_seconds * (2 ** (attempt - 1)),
        )
        return exponential + random.uniform(0.0, self._jitter_max_seconds)

    async def _create_completion(self, kwargs: dict[str, Any]) -> tuple[Any, int]:
        """Create a completion with bounded retry for transient HTTP failures."""
        for attempt in range(1, self._max_attempts + 1):
            try:
                return self._client.chat.completions.create(**kwargs), attempt - 1
            except Exception as exc:
                if not self._is_retryable(exc) or attempt == self._max_attempts:
                    raise
                delay = self._retry_delay(attempt)
                self.log.warning(
                    "model_call_retry",
                    deployment=kwargs["model"],
                    attempt=attempt,
                    max_attempts=self._max_attempts,
                    status_code=self._status_code(exc),
                    error_type=type(exc).__name__,
                    next_delay_seconds=round(delay, 3),
                )
                await asyncio.sleep(delay)

        raise AssertionError("retry loop exhausted without returning or raising")

    async def call_model(
        self,
        messages: list[dict[str, Any]],
        model: str | None = None,
        temperature: float = 0.2,
        max_tokens: int = 4096,
        tools: list[dict] | None = None,
    ) -> dict[str, Any]:
        deployment_name = self._resolve_deployment(model)

        # Messages are already OpenAI-shape. Pass through; only normalize tool_calls in
        # assistant turns (arguments must be JSON strings for OpenAI).
        openai_messages: list[dict[str, Any]] = []
        for msg in messages:
            role = msg["role"]
            new_msg: dict[str, Any] = {"role": role}
            if role == "assistant" and msg.get("tool_calls"):
                new_msg["content"] = msg.get("content") or ""
                tcs = []
                for tc in msg["tool_calls"]:
                    args = tc["function"]["arguments"]
                    if not isinstance(args, str):
                        args = json.dumps(args)
                    tcs.append(
                        {
                            "id": tc["id"],
                            "type": "function",
                            "function": {"name": tc["function"]["name"], "arguments": args},
                        }
                    )
                new_msg["tool_calls"] = tcs
            elif role == "tool":
                new_msg["content"] = msg.get("content") or ""
                new_msg["tool_call_id"] = msg.get("tool_call_id", "")
            else:
                new_msg["content"] = msg.get("content")
            openai_messages.append(new_msg)

        kwargs: dict[str, Any] = {
            "model": deployment_name,
            "messages": openai_messages,
            "max_completion_tokens": max_tokens,
            "temperature": temperature,
        }
        oai_tools = _translate_tools(tools)
        if oai_tools:
            kwargs["tools"] = oai_tools

        self.log.info(
            "calling_model",
            deployment=deployment_name,
            message_count=len(openai_messages),
            has_tools=oai_tools is not None,
        )

        try:
            response, retry_count = await self._create_completion(kwargs)
        except Exception as exc:
            trace_call(
                provider=self.name, model=deployment_name, messages=messages,
                tools=tools, response=None, error=f"{type(exc).__name__}: {exc}",
            )
            raise

        choice = response.choices[0]
        msg = choice.message

        # Normalize tool calls back to runtime shape.
        tool_calls_out: list[dict[str, Any]] = []
        for tc in msg.tool_calls or []:
            tool_calls_out.append(
                {
                    "id": tc.id,
                    "function": {
                        "name": tc.function.name,
                        "arguments": tc.function.arguments,
                    },
                }
            )

        usage = response.usage
        result = {
            "content": msg.content,
            "finish_reason": choice.finish_reason,
            "tool_calls": tool_calls_out or None,
            "resolved_model": deployment_name,
            "retry_count": retry_count,
            "degraded": retry_count > 0,
            "usage": {
                "prompt_tokens": usage.prompt_tokens if usage else 0,
                "completion_tokens": usage.completion_tokens if usage else 0,
                "total_tokens": usage.total_tokens if usage else 0,
            },
        }
        if retry_count:
            self.log.warning(
                "model_call_recovered",
                deployment=deployment_name,
                retry_count=retry_count,
                degraded=True,
            )
        trace_call(
            provider=self.name, model=deployment_name, messages=messages,
            tools=tools, response=result,
        )
        return result
