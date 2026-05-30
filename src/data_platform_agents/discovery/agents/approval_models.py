"""Models for the approval-capture sub-agent (#55688)."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from ..schemas import ApprovalEvidence, DecisionApprover

#: Whether the artifact constitutes approval of the decision.
ApprovalVerdict = Literal["approved", "not_approved", "ambiguous"]


class CaptureResult(BaseModel):
    """Outcome of inspecting one artifact for approval of one decision.

    ``evidence`` is the structured proof (email / meeting) when an approving
    statement was found AND verified against the artifact. ``approver`` is
    populated when derivable (email gives the address); for meeting approval
    the approver usually comes from the ADR's pre-assigned approver. ``written``
    is True only when the ADR was actually transitioned to ``approved``.
    """

    model_config = ConfigDict(extra="ignore")

    decision_id: str
    verdict: ApprovalVerdict
    evidence: ApprovalEvidence | None = None
    approver: DecisionApprover | None = None
    written: bool = False
    reason: str = ""
