"""Discovery workflows — deterministic orchestration of the sub-agents.

:class:`DiscoveryIntakeWorkflow` (#55689) chains one ingestion event through
normalize → extract → contradiction-find → catalog-maintain → decision-track →
(decision-index sync) → gap-analyse against a single engagement repo, and emits
a structured run summary.
"""

from __future__ import annotations

from .intake import DiscoveryIntakeWorkflow, IntakeRunSummary, StageResult

__all__ = ["DiscoveryIntakeWorkflow", "IntakeRunSummary", "StageResult"]
