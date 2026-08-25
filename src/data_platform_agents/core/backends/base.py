"""Abstract base class for LLM provider backends.

The runtime delegates all model calls to a concrete backend. Backends are
selected at AgentRuntime construction time via the `LLM_BACKEND` env var
(or the `backend` constructor arg). Sub-agents and workflows only ever see
the runtime's normalized response shape — they don't know which provider
is serving them.

Normalized response shape (returned by `call_model`):

    {
        "content": str | None,            # concatenated assistant text
        "finish_reason": str | None,      # provider-specific stop reason
        "tool_calls": list[dict] | None,  # OpenAI-style: [{id, function: {name, arguments}}]
        "usage": {
            "prompt_tokens": int,
            "completion_tokens": int,
            "total_tokens": int,
        },
    }

Normalized message shape (accepted by `call_model`):

    {"role": "system" | "user" | "assistant" | "tool", "content": str | list, ...}

This shape is OpenAI-compatible. Backends translate to/from their native
SDK formats internally.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from typing import Any


class LLMBackend(ABC):
    """Abstract LLM backend. Implementations: Anthropic, Azure OpenAI, FoundryClaude."""

    #: Human-readable provider name (used in logging).
    name: str = "abstract"

    @abstractmethod
    async def call_model(
        self,
        messages: list[dict[str, Any]],
        model: str | None = None,
        temperature: float = 0.2,
        max_tokens: int = 4096,
        tools: list[dict] | None = None,
    ) -> dict[str, Any]:
        """Send messages to the LLM and return a normalized response.

        Args:
            messages: OpenAI-style message list (role/content/tool_calls/tool_call_id).
            model: Provider-specific model id. If None, the backend uses its default.
            temperature: Sampling temperature (0.0-1.0).
            max_tokens: Maximum tokens to generate.
            tools: Tool definitions (OpenAI-style — backends convert if needed).

        Returns:
            Normalized response dict (see module docstring).
        """
        raise NotImplementedError
