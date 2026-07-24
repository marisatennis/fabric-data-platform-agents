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

import json
import os
import time
from typing import Any

import structlog
from openai import AzureOpenAI

from .base import LLMBackend
from .trace import trace_call

logger = structlog.get_logger()


def _translate_tools(tools: list[dict] | None) -> list[dict] | None:
    """Accept tools in either Claude shape or OpenAI shape; emit OpenAI shape.

    Claude:  {"name": ..., "description": ..., "input_schema": {...}}
    OpenAI:  {"type": "function", "function": {"name": ..., "description": ..., "parameters": {...}}}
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
        )
        self.log = logger.bind(component="backend", provider=self.name)

    async def call_model(
        self,
        messages: list[dict[str, Any]],
        model: str | None = None,
        temperature: float = 0.2,
        max_tokens: int = 4096,
        tools: list[dict] | None = None,
    ) -> dict[str, Any]:
        # Sub-agents may pass a Claude model id; ignore it — we use the configured deployment.
        deployment_name = model if (model and model.startswith("gpt-")) else self.deployment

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

        started = time.perf_counter()
        try:
            response = self._client.chat.completions.create(**kwargs)
        except Exception as exc:
            trace_call(
                provider=self.name, model=deployment_name, messages=messages,
                tools=tools, response=None, error=f"{type(exc).__name__}: {exc}",
                duration_ms=int((time.perf_counter() - started) * 1000),
            )
            raise
        duration_ms = int((time.perf_counter() - started) * 1000)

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
            "usage": {
                "prompt_tokens": usage.prompt_tokens if usage else 0,
                "completion_tokens": usage.completion_tokens if usage else 0,
                "total_tokens": usage.total_tokens if usage else 0,
            },
        }
        trace_call(
            provider=self.name, model=deployment_name, messages=messages,
            tools=tools, response=result, duration_ms=duration_ms,
        )
        return result
