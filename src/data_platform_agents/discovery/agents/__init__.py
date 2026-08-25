"""Discovery sub-agents.

LLM-backed agents that operate on the normalized artifacts and the engagement
repo. They share the provider-agnostic runtime in
:mod:`data_platform_agents.core` with the build agents, but are scoped to the
discovery (pre-build) phase.

Present:
  - :class:`DiscoveryExtractor` (#55682) — one artifact in, four cited streams out.
  - :class:`CatalogMaintainer` (#55684) — extraction in, classified, written to
    the requirements catalog with high-precision merge discipline.

Planned siblings (not yet built): contradiction finder (#55685), decision
tracker (#55683), gap analyst (#55686), approval capture (#55688).
"""

from __future__ import annotations

from .catalog_merge import (
    MergeError,
    apply_proposals,
    apply_structural_items,
    retire_requirements_for_decision,
    sync_decision_index,
)
from .gap_analyst import GapAnalyst, detect_gaps
from .gap_models import EmailDraft, Gap, GapReport
from .catalog_models import (
    CatalogProposals,
    Classification,
    Contradiction,
    DecisionProposal,
    MaintainerReport,
    OpenQuestionProposal,
    RequirementProposal,
    Withdrawal,
)
from .extraction import (
    ArtifactKind,
    DroppedItem,
    ExtractedDecision,
    ExtractedCatalogItem,
    ExtractedOpenQuestion,
    ExtractedRequirement,
    ExtractionResult,
    GuardViolation,
    NormalizedArtifact,
    verify_citation,
)
from .approval_capture import ApprovalCapture
from .approval_models import ApprovalVerdict, CaptureResult
from .contradiction_finder import ContradictionFinder
from .contradiction_models import (
    ConflictSide,
    ContradictionFinding,
    ContradictionReport,
)
from .decision_lifecycle import apply_supersession, can_transition, transition
from .decision_tracker import (
    ApprovalRequest,
    DecisionTracker,
    DecisionTrackerReport,
)
from .extractor import PROMPT_VERSION, DiscoveryExtractor
from .maintainer import CatalogMaintainer
from .consolidation import (
    ConsolidationGroup, ConsolidationPlan, ConsolidationReport, apply_consolidation,
)
from .consolidator import CatalogConsolidator

__all__ = [
    # extractor (#55682)
    "ArtifactKind",
    "DiscoveryExtractor",
    "DroppedItem",
    "ExtractedDecision",
    "ExtractedCatalogItem",
    "ExtractedOpenQuestion",
    "ExtractedRequirement",
    "ExtractionResult",
    "GuardViolation",
    "NormalizedArtifact",
    "PROMPT_VERSION",
    "verify_citation",
    # catalog maintainer (#55684)
    "CatalogMaintainer",
    "apply_proposals",
    "apply_structural_items",
    "sync_decision_index",
    "retire_requirements_for_decision",
    "MergeError",
    "CatalogProposals",
    "Classification",
    "Contradiction",
    "Withdrawal",
    "DecisionProposal",
    "MaintainerReport",
    "OpenQuestionProposal",
    "RequirementProposal",
    "ConsolidationGroup",
    "ConsolidationPlan",
    "ConsolidationReport",
    "apply_consolidation",
    "CatalogConsolidator",
    # decision tracker (#55683)
    "DecisionTracker",
    "DecisionTrackerReport",
    "ApprovalRequest",
    "transition",
    "can_transition",
    "apply_supersession",
    # contradiction finder (#55685)
    "ContradictionFinder",
    "ContradictionFinding",
    "ContradictionReport",
    "ConflictSide",
    # approval capture (#55688)
    "ApprovalCapture",
    "CaptureResult",
    "ApprovalVerdict",
    # gap analyst (#55686)
    "GapAnalyst",
    "detect_gaps",
    "Gap",
    "GapReport",
    "EmailDraft",
]
