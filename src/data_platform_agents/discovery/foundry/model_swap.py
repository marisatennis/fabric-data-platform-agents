"""Model-swap layer for the discovery sub-agents (#55687).

The point: let an individual sub-agent be pointed at a different model (and,
later, the Anthropic-via-Foundry backend) **without touching its call site**.
Every discovery sub-agent already resolves its model through
``runtime.get_agent_config(self.name.lower())``. This layer centralises that
resolution so a swap is a config/env change, not a code change.

Resolution order for a given agent (e.g. ``DiscoveryExtractor`` →
``discoveryextractor``):

    DISCOVERY_MODEL_<AGENTKEY>   (per-agent override env var)
    DISCOVERY_MODEL_DEFAULT      (engagement-wide default)
    explicit ``default`` arg     (v1: gpt-4o / gpt-5.1)

``install(runtime)`` rebinds ``runtime.get_agent_config`` so all sub-agents
constructed against that runtime pick up the policy with zero call-site changes.

Backend note: the runtime is single-backend today (anthropic | azure_openai;
``foundry_claude`` is reserved). Per-agent *backend* routing — e.g. moving just
the extractor to Anthropic-via-Foundry — needs the runtime to hold multiple
backends; :meth:`backend_for` records the intent now and is wired when that
lands. Until then it returns the active backend for every agent.
"""

from __future__ import annotations

import os
from typing import Any, Callable


def _agent_key(agent_name: str) -> str:
    """`DiscoveryExtractor` -> `discoveryextractor` -> env suffix `EXTRACTOR`.

    Matches ``BaseAgent.name.lower()`` (what agents pass to get_agent_config),
    and derives a readable env suffix by stripping the ``discovery`` prefix."""
    key = agent_name.lower()
    suffix = key[len("discovery"):] if key.startswith("discovery") else key
    return suffix.upper()


class DiscoveryModelPolicy:
    """Resolves per-agent model (and backend intent) for discovery sub-agents."""

    def __init__(self, *, default_model: str = "gpt-4o", default_backend: str | None = None,
                 overrides: dict[str, str] | None = None) -> None:
        self.default_model = default_model
        self.default_backend = default_backend
        # explicit overrides keyed by the agent's get_agent_config key (lower)
        self._overrides = {k.lower(): v for k, v in (overrides or {}).items()}

    def resolve(self, agent_config_key: str) -> str:
        """Return the model deployment for an agent (the key it passes to
        ``get_agent_config``, e.g. ``discoveryextractor``)."""
        if agent_config_key in self._overrides:
            return self._overrides[agent_config_key]
        env_specific = os.environ.get(f"DISCOVERY_MODEL_{_agent_key(agent_config_key)}")
        if env_specific:
            return env_specific
        return os.environ.get("DISCOVERY_MODEL_DEFAULT", self.default_model)

    def backend_for(self, agent_config_key: str) -> str | None:
        """Intended backend for an agent. v1: the active backend for all (the
        runtime is single-backend); the per-agent override env var
        ``DISCOVERY_BACKEND_<AGENTKEY>`` is read so the routing is ready when the
        runtime supports multiple backends."""
        return os.environ.get(
            f"DISCOVERY_BACKEND_{_agent_key(agent_config_key)}", self.default_backend)

    def agent_config(self, agent_config_key: str) -> dict[str, Any]:
        return {"model": self.resolve(agent_config_key)}

    def install(self, runtime) -> Callable[[str], dict[str, Any]]:
        """Rebind ``runtime.get_agent_config`` to consult this policy. Returns
        the previous resolver so it can be restored. No sub-agent call site
        changes — they keep calling ``runtime.get_agent_config(name)``."""
        previous = runtime.get_agent_config
        runtime.get_agent_config = self.agent_config  # type: ignore[assignment]
        return previous
