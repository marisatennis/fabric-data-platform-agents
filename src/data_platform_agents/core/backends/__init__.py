"""LLM provider backends — Anthropic, Azure OpenAI, and Foundry Claude.

Selection is controlled by the `LLM_BACKEND` env var:

    LLM_BACKEND=anthropic        → AnthropicBackend (direct api.anthropic.com)
    LLM_BACKEND=azure_openai     → AzureOpenAIBackend (e.g. gpt-5.3-codex on Foundry)
    LLM_BACKEND=foundry_claude   → Anthropic Claude deployed in Azure AI Foundry

If not set, the factory infers a sensible default based on which env vars
are populated (so existing deployments keep working unchanged).
"""

from __future__ import annotations

import os

from .anthropic_backend import AnthropicBackend
from .azure_openai_backend import AzureOpenAIBackend
from .base import LLMBackend
from .foundry_claude_backend import FoundryClaudeBackend

__all__ = [
    "AnthropicBackend",
    "AzureOpenAIBackend",
    "FoundryClaudeBackend",
    "LLMBackend",
    "get_backend",
]


def get_backend(name: str | None = None) -> LLMBackend:
    """Instantiate the configured backend.

    Args:
        name: Explicit backend name, or None to read from LLM_BACKEND env var.

    Returns:
        A concrete LLMBackend instance.

    Raises:
        ValueError: If the backend name is unknown or required env vars are missing.
    """
    name = name or os.environ.get("LLM_BACKEND")

    # Auto-detect if not specified
    if not name:
        if os.environ.get("AZURE_OPENAI_ENDPOINT"):
            name = "azure_openai"
        elif os.environ.get("AZURE_AI_FOUNDRY_RESOURCE"):
            name = "foundry_claude"
        elif os.environ.get("ANTHROPIC_API_KEY"):
            name = "anthropic"
        else:
            raise ValueError(
                "No LLM backend configured. Set LLM_BACKEND to 'anthropic' or "
                "'azure_openai', and provide the matching env vars."
            )

    name = name.lower()
    if name == "anthropic":
        return AnthropicBackend()
    if name in ("azure_openai", "azure-openai", "openai"):
        return AzureOpenAIBackend()
    if name == "foundry_claude":
        return FoundryClaudeBackend()
    raise ValueError(
        f"Unknown LLM_BACKEND={name!r}. "
        "Expected: anthropic | azure_openai | foundry_claude"
    )
