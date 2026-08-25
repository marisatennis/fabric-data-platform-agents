"""Anthropic Claude backend (direct API).

Reads ANTHROPIC_API_KEY and calls api.anthropic.com via the official
`anthropic` SDK. The translation between the runtime's OpenAI-style message
shape and Claude's content-block format is preserved verbatim from the
original `AgentRuntime` implementation.
"""

from __future__ import annotations

import json
import os
import time
from typing import Any

import structlog
from anthropic import Anthropic

from .base import LLMBackend
from .trace import trace_call

logger = structlog.get_logger()

DEFAULT_MODEL = "claude-sonnet-4-20250514"


class AnthropicBackend(LLMBackend):
    """Calls Anthropic Claude via the public API (api.anthropic.com)."""

    name = "anthropic"
    include_temperature = True

    def __init__(self, api_key: str | None = None, default_model: str | None = None):
        self.api_key = api_key or os.environ.get("ANTHROPIC_API_KEY")
        if not self.api_key:
            raise ValueError(
                "AnthropicBackend requires an API key. "
                "Set ANTHROPIC_API_KEY env var or pass api_key to the constructor."
            )
        self._client = Anthropic(api_key=self.api_key)
        self.default_model = default_model or os.environ.get(
            "ANTHROPIC_DEFAULT_MODEL", DEFAULT_MODEL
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
        model_id = model or self.default_model

        # Separate system message and convert OpenAI-shaped messages -> Claude shape.
        system_prompt: str | None = None
        claude_messages: list[dict[str, Any]] = []

        for msg in messages:
            role = msg["role"]
            content = msg.get("content")

            if role == "system":
                system_prompt = content
            elif role == "user":
                claude_messages.append({"role": "user", "content": content})
            elif role == "assistant":
                tool_calls = msg.get("tool_calls")
                if tool_calls:
                    blocks: list[dict[str, Any]] = []
                    if content:
                        blocks.append({"type": "text", "text": content})
                    for tc in tool_calls:
                        args = tc["function"]["arguments"]
                        if isinstance(args, str):
                            args = json.loads(args)
                        blocks.append(
                            {
                                "type": "tool_use",
                                "id": tc["id"],
                                "name": tc["function"]["name"],
                                "input": args,
                            }
                        )
                    claude_messages.append({"role": "assistant", "content": blocks})
                else:
                    claude_messages.append({"role": "assistant", "content": content or ""})
            elif role == "tool":
                claude_messages.append(
                    {
                        "role": "user",
                        "content": [
                            {
                                "type": "tool_result",
                                "tool_use_id": msg.get("tool_call_id", ""),
                                "content": content or "",
                            }
                        ],
                    }
                )

        kwargs: dict[str, Any] = {
            "model": model_id,
            "messages": claude_messages,
            "max_tokens": max_tokens,
        }
        if self.include_temperature:
            kwargs["temperature"] = temperature
        if system_prompt:
            kwargs["system"] = system_prompt
        if tools:
            # Tools are passed through in Claude format (the existing convention).
            kwargs["tools"] = tools

        self.log.info(
            "calling_model",
            model=model_id,
            message_count=len(claude_messages),
            has_tools=tools is not None,
        )

        started = time.perf_counter()
        try:
            response = self._client.messages.create(**kwargs)
        except Exception as exc:
            trace_call(
                provider=self.name, model=model_id, messages=messages,
                tools=tools, response=None, error=f"{type(exc).__name__}: {exc}",
                duration_ms=int((time.perf_counter() - started) * 1000),
            )
            raise
        duration_ms = int((time.perf_counter() - started) * 1000)

        text_parts: list[str] = []
        tool_calls_out: list[dict[str, Any]] = []
        for block in response.content:
            if block.type == "text":
                text_parts.append(block.text)
            elif block.type == "tool_use":
                tool_calls_out.append(
                    {
                        "id": block.id,
                        "function": {
                            "name": block.name,
                            "arguments": json.dumps(block.input),
                        },
                    }
                )

        result = {
            "content": "\n".join(text_parts) if text_parts else None,
            "finish_reason": response.stop_reason,
            "tool_calls": tool_calls_out or None,
            "usage": {
                "prompt_tokens": response.usage.input_tokens,
                "completion_tokens": response.usage.output_tokens,
                "total_tokens": response.usage.input_tokens + response.usage.output_tokens,
            },
        }
        trace_call(
            provider=self.name, model=model_id, messages=messages,
            tools=tools, response=result, duration_ms=duration_ms,
        )
        return result
