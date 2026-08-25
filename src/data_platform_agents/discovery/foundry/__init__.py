"""Discovery Foundry coordinator (#55687).

Registers a top-level Foundry agent in demo-ai-resource whose tools run the local
discovery pipeline, plus the model-swap layer for per-agent model selection.
"""

from __future__ import annotations

from .coordinator import (
    DiscoveryFoundryConfig,
    DiscoveryFoundryCoordinator,
    build_tool_defs,
)
from .model_swap import DiscoveryModelPolicy

__all__ = [
    "DiscoveryFoundryCoordinator",
    "DiscoveryFoundryConfig",
    "build_tool_defs",
    "DiscoveryModelPolicy",
]
