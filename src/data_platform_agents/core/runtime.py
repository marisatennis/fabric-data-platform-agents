"""Agent runtime - manages model connections and agent lifecycle.

This is a thin facade. All LLM calls delegate to a pluggable backend
(see `core/backends/`), selected via the `LLM_BACKEND` env var. Sub-agents
and workflows are provider-agnostic — they only see the runtime's
`call_model()` interface and the normalized response shape.

Supported backends today:
    - anthropic       → direct api.anthropic.com (requires ANTHROPIC_API_KEY)
    - azure_openai    → e.g. gpt-5.3-codex on your Azure AI Foundry deployment

Reserved for later:
    - foundry_claude  → Claude via Foundry endpoint (waiting on Marketplace
                        Anthropic subscription on Connected Tech OpenAI)
"""

from __future__ import annotations

import os
import time
from collections import defaultdict
from pathlib import Path
from typing import Any

import structlog
import yaml

from .backends import LLMBackend, get_backend
from .guards import hitl_gate
from .trace_context import trace_step

logger = structlog.get_logger()

_USAGE_KEYS = ("calls", "tokens_in", "tokens_out", "total_tokens", "duration_ms")


def _zero_usage() -> dict[str, int]:
    return {k: 0 for k in _USAGE_KEYS}


def _extract_agent_hint(messages: list[dict[str, Any]]) -> str:
    """Best-effort extract of the agent's name from its system prompt."""
    for m in messages:
        if m.get("role") != "system":
            continue
        content = m.get("content")
        if isinstance(content, str):
            return content.strip().split("\n", 1)[0][:160]
    return ""


class AgentRuntime:
    """Runtime environment for agents.

    Manages:
        - Pluggable LLM backend (Anthropic / Azure OpenAI / future Foundry-Claude)
        - Configuration loading
        - Tool registration
    """

    def __init__(
        self,
        config_path: str | Path | None = None,
        api_key: str | None = None,
        backend: str | LLMBackend | None = None,
    ):
        """Initialize the agent runtime.

        Args:
            config_path: Path to settings.yaml.
            api_key: Anthropic API key (back-compat; only used when the
                anthropic backend is selected and ANTHROPIC_API_KEY isn't set).
            backend: Either a backend name string ("anthropic" / "azure_openai")
                or an already-constructed LLMBackend instance. If None, the
                factory reads LLM_BACKEND env var or auto-detects.
        """
        self.config = self._load_config(config_path)

        # Back-compat: if a Claude api_key was passed positionally, surface it
        # to the env so the AnthropicBackend can pick it up.
        if api_key and not os.environ.get("ANTHROPIC_API_KEY"):
            os.environ["ANTHROPIC_API_KEY"] = api_key

        if isinstance(backend, LLMBackend):
            self._backend: LLMBackend = backend
        else:
            self._backend = get_backend(backend)

        self.log = logger.bind(component="runtime", provider=self._backend.name)
        self.log.info("runtime_ready")

        # Per-agent model usage (calls / tokens / latency) accumulated across a
        # run, for cost accounting in run reports (#58931). Keyed by agent name.
        self._model_usage: dict[str, dict[str, int]] = defaultdict(_zero_usage)

    # ------------------------------------------------------------------ config

    def _load_config(self, config_path: str | Path | None) -> dict[str, Any]:
        """Load configuration from YAML file."""
        if config_path is None:
            config_path = (
                Path(__file__).parent.parent.parent.parent / "config" / "settings.yaml"
            )

        config_path = Path(config_path)
        if not config_path.exists():
            logger.warning("config_not_found", path=str(config_path))
            return {}

        with open(config_path) as f:
            cfg = yaml.safe_load(f) or {}
        return self._expand_env_vars(cfg)

    def _expand_env_vars(self, obj: Any) -> Any:
        """Recursively expand ${VAR} environment variables in config."""
        if isinstance(obj, str):
            if obj.startswith("${") and obj.endswith("}"):
                var_name = obj[2:-1]
                return os.environ.get(var_name, obj)
            return obj
        if isinstance(obj, dict):
            return {k: self._expand_env_vars(v) for k, v in obj.items()}
        if isinstance(obj, list):
            return [self._expand_env_vars(item) for item in obj]
        return obj

    # ------------------------------------------------------------------ access

    def get_agent_config(self, agent_name: str) -> dict[str, Any]:
        """Get configuration for a specific agent."""
        agents = self.config.get("agents", {})
        return agents.get(agent_name, {})

    def get_path(self, key: str) -> Path:
        """Get a configured path."""
        paths = self.config.get("paths", {})
        return Path(paths.get(key, ""))

    def get_ado_config(self) -> dict[str, Any]:
        """Get Azure DevOps configuration."""
        return self.config.get("azure", {}).get("devops", {})

    def get_fabric_config(self) -> dict[str, Any]:
        """Get Microsoft Fabric configuration."""
        return self.config.get("azure", {}).get("fabric", {})

    @property
    def backend_name(self) -> str:
        """Name of the active LLM provider backend."""
        return self._backend.name

    # ----------------------------------------------------------------- LLM call

    async def call_model(
        self,
        messages: list[dict[str, Any]],
        model: str = "claude-sonnet-4-20250514",
        temperature: float = 0.2,
        max_tokens: int = 4096,
        tools: list[dict] | None = None,
        agent: str | None = None,
    ) -> dict[str, Any]:
        """Send messages to the active LLM backend, return normalized response.

        The interface is unchanged from earlier versions: sub-agents need not
        be aware which backend is serving the request.

        Honours ``HITL_REQUIRE_APPROVAL`` (comma-separated agent names): if
        the current agent matches, the call blocks on operator approval at
        the TTY before proceeding. No-op when stdin is not a TTY.

        ``agent`` names the caller for the conversation trace (see
        ``core/trace_context.py``). Optional and inert unless tracing is on.
        """
        # Human-in-the-loop guard (opt-in via HITL_REQUIRE_APPROVAL env var).
        hitl_gate(_extract_agent_hint(messages))

        # Trace attribution (conversation view) and cost accounting (#58931)
        # coexist: the call is wrapped for tracing, and its usage + latency are
        # accumulated per agent afterwards.
        started_ns = time.perf_counter_ns()
        with trace_step(agent=agent):
            response = await self._backend.call_model(
                messages=messages,
                model=model,
                temperature=temperature,
                max_tokens=max_tokens,
                tools=tools,
            )
        duration_ms = (time.perf_counter_ns() - started_ns) // 1_000_000
        self._accumulate_usage(agent or _extract_agent_hint(messages) or "(unknown)",
                               response, duration_ms)
        return response

    def _accumulate_usage(self, agent: str, response: dict[str, Any],
                          duration_ms: int) -> None:
        usage = response.get("usage") or {}
        tokens_in = int(usage.get("prompt_tokens") or 0)
        tokens_out = int(usage.get("completion_tokens") or 0)
        totals = self._model_usage[agent]
        totals["calls"] += 1
        totals["tokens_in"] += tokens_in
        totals["tokens_out"] += tokens_out
        totals["total_tokens"] += int(usage.get("total_tokens") or tokens_in + tokens_out)
        totals["duration_ms"] += duration_ms

    def usage_snapshot(
        self, agent_names: list[str] | tuple[str, ...] = ()
    ) -> dict[str, Any]:
        """Per-agent + total model usage for a run report (#58931).

        Returns detached copies so callers can't mutate the live accumulator.
        Zero-call agents named in ``agent_names`` are surfaced with zeros.
        """
        names = set(agent_names) | set(self._model_usage)
        by_agent = {name: dict(self._model_usage.get(name) or _zero_usage())
                    for name in sorted(names)}
        totals = {k: sum(u[k] for u in by_agent.values()) for k in _USAGE_KEYS}
        return {"by_agent": by_agent, "totals": totals}
