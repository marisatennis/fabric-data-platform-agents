"""Discovery-agent guardrails — runtime enforcement, not prompt instructions.

The schemas in :mod:`.schemas` already enforce structural invariants (no
requirement without a citation, no approved decision without evidence). This
module enforces **operational** invariants — what an agent is *allowed to do*
at runtime, regardless of what its prompt suggests.

Four policies, all off by default; sub-agents and the coordinator opt in by
constructing them and calling ``check_*`` at the right boundary:

1. :class:`WriteMetadataPolicy` — catalog/decision/signoff/questionnaire
   writes must declare a non-empty ``prompt_version`` and ``input_hashes``.
   Without these the write log can't defend a write against a "who said?"
   challenge. Sub-agents construct an :class:`EngagementRepo` with this
   policy wired in; tests don't.

2. :class:`DraftsOnlyEmailPolicy` — refuses any external-send call. The gap
   analyst (#55686) and the approval-capture sub-agent (#55688) draft emails
   for the consultant to review and send; nothing in v1 sends directly.

3. :class:`ContradictionResolutionPolicy` — open questions can only be moved
   off ``open`` with an explicit ``by_human=True`` flag. The contradiction
   finder can flag, but never resolve.

4. :class:`PhaseTransitionPolicy` — phase changes must move one step
   forward through use_case → data_custodians → sources_quality →
   design_refinement → locked, unless ``allow_back=True`` is set for an
   explicit consultant-driven rollback.

ADO #55677. Composes with the schemas from #55679 and the repo tools from
#55675.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Literal

from .schemas import OpenQuestionStatus, Phase


class GuardViolation(Exception):
    """A discovery agent attempted an operation the guards refused."""


# =============================================================================
# 1. Write metadata — require prompt_version + input_hashes on every write
# =============================================================================


class WriteMetadataPolicy:
    """Enforce that every engagement-repo write carries reproducibility metadata.

    Without ``prompt_version`` we can't tell which version of the agent
    produced a write (and so can't re-run it deterministically). Without
    ``input_hashes`` we can't tell which transcripts/emails the write was
    derived from. The write log captures both — but only if they were passed
    in. This policy makes them mandatory at the EngagementRepo write boundary.

    Optional ``require_model`` (default True) also requires a model name.
    """

    def __init__(self, *, require_model: bool = True) -> None:
        self._require_model = require_model

    def check(
        self,
        *,
        writer: str,
        prompt_version: str | None,
        model: str | None,
        input_hashes: Sequence[str] | None,
    ) -> None:
        if not writer or not writer.strip():
            raise GuardViolation("write requires a non-empty writer name")
        if not prompt_version or not prompt_version.strip():
            raise GuardViolation(
                f"writer={writer!r}: write requires a non-empty prompt_version"
            )
        if self._require_model and (not model or not model.strip()):
            raise GuardViolation(
                f"writer={writer!r}: write requires a non-empty model name"
            )
        if not input_hashes:
            raise GuardViolation(
                f"writer={writer!r}: write requires non-empty input_hashes "
                f"(the SHA-256 hashes of the upstream artifacts this write was derived from)"
            )


# =============================================================================
# 2. Drafts-only email — no external sends from agents in v1
# =============================================================================


EmailKind = Literal["draft", "send"]


class DraftsOnlyEmailPolicy:
    """Refuse any external-send call. Drafts are unrestricted.

    Sub-agents that produce follow-up emails or approval-request emails call
    :meth:`check` before invoking the underlying email tool. ``kind='draft'``
    is always allowed; ``kind='send'`` always raises.
    """

    def check(self, *, kind: EmailKind, recipient: str, subject: str) -> None:
        if kind == "draft":
            return
        if kind == "send":
            raise GuardViolation(
                f"DraftsOnlyEmail: refusing to send {subject!r} to {recipient!r}. "
                f"v1 is drafts-only — the consultant reviews and sends."
            )
        raise GuardViolation(f"Unknown email kind: {kind!r}")


# =============================================================================
# 3. Contradiction resolution — open questions need a human to resolve
# =============================================================================


class ContradictionResolutionPolicy:
    """Open questions can be flagged by the contradiction finder, but never
    auto-resolved. Moving an OQ off ``open`` requires ``by_human=True``.

    This is the "contradiction detection is the killer feature" promise from
    the design — the agent surfaces, the human decides.
    """

    def check_transition(
        self,
        *,
        oq_id: str,
        from_status: OpenQuestionStatus,
        to_status: OpenQuestionStatus,
        by_human: bool,
    ) -> None:
        if from_status == to_status:
            return  # no-op
        if to_status == "open":
            return  # re-opening is fine (auto or human)
        if not by_human:
            raise GuardViolation(
                f"OQ {oq_id}: can only move from {from_status!r} to {to_status!r} "
                f"with by_human=True; the agent flags but does not resolve"
            )


# =============================================================================
# 4. Phase transitions — must follow sequence unless explicitly rolled back
# =============================================================================


class PhaseTransitionPolicy:
    """Phase advances follow the canonical sequence; back-steps need
    ``allow_back=True`` (intended for consultant-initiated re-opens, not
    agent-initiated regressions).
    """

    ORDER: tuple[Phase, ...] = (
        "use_case",
        "data_custodians",
        "sources_quality",
        "design_refinement",
        "locked",
    )

    def check(
        self,
        *,
        from_phase: Phase,
        to_phase: Phase,
        allow_back: bool = False,
    ) -> None:
        if from_phase == to_phase:
            return  # no-op (e.g. re-saving the catalog)
        try:
            i_from = self.ORDER.index(from_phase)
            i_to = self.ORDER.index(to_phase)
        except ValueError as e:
            raise GuardViolation(f"Unknown phase in transition: {e}") from e

        if i_to == i_from + 1:
            return  # forward by one — the happy path
        if i_to > i_from + 1:
            raise GuardViolation(
                f"Phase transition from {from_phase!r} to {to_phase!r} skips "
                f"{', '.join(self.ORDER[i_from + 1 : i_to])!r}; advance one phase at a time"
            )
        # i_to < i_from — rollback
        if allow_back:
            return
        raise GuardViolation(
            f"Phase transition from {from_phase!r} to {to_phase!r} is a rollback; "
            f"requires allow_back=True"
        )
