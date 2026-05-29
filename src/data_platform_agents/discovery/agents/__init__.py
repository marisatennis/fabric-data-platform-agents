"""Discovery sub-agents.

LLM-backed agents that operate on the normalized artifacts and the engagement
repo. They share the provider-agnostic runtime in
:mod:`data_platform_agents.core` with the build agents, but are scoped to the
discovery (pre-build) phase.

Present:
  - :class:`DiscoveryExtractor` (#55682) — one artifact in, four cited streams out.

Planned siblings (not yet built): contradiction finder (#55685), catalog
maintainer, decision tracker, gap analyst (#55686), approval capture (#55688).
"""

from __future__ import annotations

from .extraction import (
    ArtifactKind,
    DroppedItem,
    ExtractedDecision,
    ExtractedOpenQuestion,
    ExtractedRequirement,
    ExtractionResult,
    GuardViolation,
    NormalizedArtifact,
    verify_citation,
)
from .extractor import PROMPT_VERSION, DiscoveryExtractor

__all__ = [
    "ArtifactKind",
    "DiscoveryExtractor",
    "DroppedItem",
    "ExtractedDecision",
    "ExtractedOpenQuestion",
    "ExtractedRequirement",
    "ExtractionResult",
    "GuardViolation",
    "NormalizedArtifact",
    "PROMPT_VERSION",
    "verify_citation",
]
