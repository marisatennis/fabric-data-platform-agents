"""Deterministic ADR lifecycle state machine for the decision tracker (#55683).

The :class:`~...schemas.DecisionRecord` schema already enforces the *content*
invariants (approved needs evidence + date_decided; superseded needs
superseded_by; dates consistent). This module enforces the *transition*
invariants — which status moves are legal — and performs the supersede
cascade. Pure functions, no LLM, no I/O: the agent in
:mod:`.decision_tracker` calls these to advance a record and re-persists the
result.

Legal transitions::

    proposed ──▶ approved      (needs approval_evidence + date_decided)
    proposed ──▶ rejected
    proposed ──▶ superseded    (needs superseded_by)
    approved ──▶ superseded    (needs superseded_by)
    rejected, superseded       terminal

A backward move (e.g. approved ──▶ proposed) is refused unless
``allow_reopen=True`` — the consultant-driven escape hatch, mirroring the
PhaseTransitionPolicy rollback flag.
"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import date

from ..guards import GuardViolation
from ..schemas import ApprovalEvidence, DecisionRecord, DecisionStatus

#: status -> set of statuses it may move to (forward moves).
LEGAL_TRANSITIONS: dict[DecisionStatus, set[DecisionStatus]] = {
    "proposed": {"approved", "rejected", "superseded"},
    "approved": {"superseded"},
    "rejected": set(),
    "superseded": set(),
}


def can_transition(
    from_status: DecisionStatus, to_status: DecisionStatus, *, allow_reopen: bool = False
) -> bool:
    """Whether ``from_status`` may move to ``to_status``."""
    if from_status == to_status:
        return True  # no-op (e.g. re-saving)
    if to_status in LEGAL_TRANSITIONS.get(from_status, set()):
        return True
    # backward move (reopen) — only with the explicit flag
    return allow_reopen and to_status == "proposed"


def transition(
    record: DecisionRecord,
    to_status: DecisionStatus,
    *,
    date_decided: date | None = None,
    approval_evidence: Sequence[ApprovalEvidence] | None = None,
    superseded_by: str | None = None,
    allow_reopen: bool = False,
) -> DecisionRecord:
    """Return a new :class:`DecisionRecord` moved to ``to_status``.

    Enforces the legal-transition table and supplies the fields each target
    status requires, then re-validates through the schema so the content
    invariants (approved⇒evidence+date, superseded⇒superseded_by) are not
    bypassed by ``model_copy``. Raises :class:`GuardViolation` on an illegal
    transition or missing required field.
    """
    if not can_transition(record.status, to_status, allow_reopen=allow_reopen):
        raise GuardViolation(
            f"Decision {record.id}: illegal transition {record.status!r} -> "
            f"{to_status!r}"
            + ("" if to_status != "proposed" else " (reopen requires allow_reopen=True)")
        )

    update: dict = {"status": to_status}

    if to_status == "approved":
        evidence = list(approval_evidence or []) or list(record.approval_evidence)
        if not evidence:
            raise GuardViolation(
                f"Decision {record.id}: approving requires at least one "
                f"approval_evidence entry"
            )
        decided = date_decided or record.date_decided
        if decided is None:
            raise GuardViolation(
                f"Decision {record.id}: approving requires date_decided"
            )
        update["approval_evidence"] = evidence
        update["date_decided"] = decided

    elif to_status == "superseded":
        target = superseded_by or record.superseded_by
        if not target:
            raise GuardViolation(
                f"Decision {record.id}: superseding requires superseded_by (the "
                f"ID of the decision that replaces it)"
            )
        if target == record.id:
            raise GuardViolation(f"Decision {record.id} cannot be superseded by itself")
        update["superseded_by"] = target

    elif to_status == "rejected":
        # nothing extra required
        pass

    updated = record.model_copy(update=update)
    # Re-validate so schema invariants run (model_copy skips validators).
    return DecisionRecord.model_validate(updated.model_dump(mode="json", by_alias=True))


def apply_supersession(
    old: DecisionRecord, new_id: str, *, date_decided: date | None = None
) -> DecisionRecord:
    """Cascade: mark ``old`` superseded by ``new_id``.

    Convenience wrapper around :func:`transition` for the common case where a
    newly-approved decision replaces an earlier one. The *new* record should
    carry ``supersedes=old.id`` (set by the agent when it drafts it); this
    updates the *old* one.
    """
    return transition(old, "superseded", superseded_by=new_id, date_decided=date_decided)
