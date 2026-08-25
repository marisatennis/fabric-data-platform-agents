"""Approval-capture sub-agent (#55688).

Two ingestion paths, both producing first-class, *verified* approval evidence
written onto the ADR:

(a) **Email approval** — parse a client's reply for explicit approval of a
    decision; emit :class:`EmailEvidence` (message-id + verbatim quote + sender).
(b) **Meeting approval** — given a transcript and a decision, find the turn
    where it was confirmed; emit :class:`MeetingEvidence` (timestamp + speaker +
    verbatim quote).

The integrity rule mirrors the extractor's citations: the approving quote MUST
appear in the artifact, and the structured fields (message-id, timestamp,
speaker) are taken from the artifact, never from the model — a fabricated
approval is the worst possible failure for a defensible decision log. When the
verdict is ``approved`` and a real approver is available, the ADR is
transitioned ``proposed → approved`` via the deterministic lifecycle; otherwise
the evidence is returned for a human/orchestrator to finalize.
"""

from __future__ import annotations

import json
import re
from datetime import date
from typing import TYPE_CHECKING, Any

from ...core.base_agent import AgentContext, AgentResult, AgentStatus, BaseAgent
from ..repo import EngagementRepo
from ..schemas import (
    DecisionApprover,
    DecisionRecord,
    EmailEvidence,
    MeetingEvidence,
)
from ..normalizers import NormalizedEmail, NormalizedTranscript
from .approval_models import ApprovalVerdict, CaptureResult
from .decision_lifecycle import transition

# Placeholder approver name used by the decision tracker for proposed ADRs.
_PLACEHOLDER_APPROVER_NAME = "TBD"

if TYPE_CHECKING:
    from ...core.runtime import AgentRuntime

PROMPT_VERSION = "discovery-approval-capture/v1"
_DEFAULT_MODEL = "gpt-4o"
_TEMPERATURE = 0.0
_MAX_TOKENS = 2048

_WS_RE = re.compile(r"\s+")


def _norm(text: str) -> str:
    return _WS_RE.sub(" ", text or "").strip().casefold()


class ApprovalCapture(BaseAgent):
    """Captures verified approval evidence (email or meeting) for a decision."""

    name = "DiscoveryApprovalCapture"
    description = "Parses an email reply or meeting transcript for verified approval of a decision."

    @property
    def system_prompt(self) -> str:
        return """You determine whether an artifact APPROVES a specific decision.

You are given a decision (id + title) and either an email or a set of meeting
turns. Decide: does the text contain an EXPLICIT approval of THIS decision (not
mere discussion)? Return ONLY JSON:
{"verdict":"approved|not_approved|ambiguous",
 "quote":"<verbatim text that constitutes the approval, copied exactly>",
 "approver_name":"<who approved, if identifiable, else null>",
 "approver_role":"business|technical|null"}

- `quote` MUST be copied verbatim from the artifact (it will be verified).
- "approved" only for clear sign-off ("yes, approved", "we agree", "signed off",
  "go ahead"). Tentative or conditional language => "ambiguous".
- If it does not concern this decision at all => "not_approved" with quote "".
"""

    def _setup_tools(self) -> None:
        return None

    # --------------------------------------------------------------- email path

    async def capture_from_email(
        self, email: NormalizedEmail, *, repo: EngagementRepo, decision_id: str,
        today: date, eml_evidence_ref: str | None = None,
        prompt_version: str = PROMPT_VERSION, write: bool = True,
    ) -> CaptureResult:
        record, body = repo.read_decision(decision_id)
        verdict, quote, name, role = await self._judge(
            record, f"EMAIL\nfrom: {email.from_address}\nsubject: {email.subject or ''}\n\n{email.body_text}")

        if verdict != "approved":
            return CaptureResult(decision_id=decision_id, verdict=verdict,
                                 reason="no explicit approval found")
        if not self._quote_in(quote, f"{email.subject or ''} {email.body_text}"):
            return CaptureResult(decision_id=decision_id, verdict="ambiguous",
                                 reason="approval quote not found verbatim in the email")

        evidence = EmailEvidence(
            message_id=email.message_id, subject=email.subject,
            from_=email.from_address, received_at=email.sent_at,
            sharepoint_url=eml_evidence_ref, quote=quote.strip(),
        )
        approver = DecisionApprover(name=(name or email.from_address),
                                    role=(role if role in ("business", "technical") else "business"),
                                    email=email.from_address)
        return self._finalize(repo, record, body, evidence, approver, today, prompt_version, write)

    # ------------------------------------------------------------ meeting path

    async def capture_from_meeting(
        self, transcript: NormalizedTranscript, *, repo: EngagementRepo, decision_id: str,
        today: date, meeting_id: str, sharepoint_url: str | None = None,
        approver: DecisionApprover | None = None,
        prompt_version: str = PROMPT_VERSION, write: bool = True,
    ) -> CaptureResult:
        record, body = repo.read_decision(decision_id)
        turns_text = "\n".join(f"[{t.start}] {t.speaker or 'UNKNOWN'}: {t.text}" for t in transcript.turns)
        verdict, quote, name, role = await self._judge(record, f"MEETING TURNS\n{turns_text}")

        if verdict != "approved":
            return CaptureResult(decision_id=decision_id, verdict=verdict,
                                 reason="no explicit approval found")
        # Derive timestamp + speaker from the actual turn that contains the quote
        # (never trust model-supplied structured fields).
        turn = self._find_turn(quote, transcript)
        if turn is None:
            return CaptureResult(decision_id=decision_id, verdict="ambiguous",
                                 reason="approval quote not found verbatim in any single turn")

        evidence = MeetingEvidence(
            meeting_id=meeting_id, sharepoint_url=sharepoint_url,
            timestamp=turn.start, speaker=turn.speaker or (name or "unknown"),
            quote=quote.strip(),
        )
        # Approver: prefer caller-supplied, else the ADR's existing real approver.
        eff_approver = approver
        if eff_approver is None and record.approver.name != _PLACEHOLDER_APPROVER_NAME:
            eff_approver = record.approver
        return self._finalize(repo, record, body, evidence, eff_approver, today, prompt_version, write)

    # --------------------------------------------------------------- internals

    def _finalize(self, repo, record: DecisionRecord, body: str, evidence, approver,
                  today: date, prompt_version: str, write: bool) -> CaptureResult:
        """Transition the ADR to approved when we have a real approver; else
        return the verified evidence for a human to finalize."""
        if approver is None or approver.name == _PLACEHOLDER_APPROVER_NAME:
            return CaptureResult(
                decision_id=record.id, verdict="approved", evidence=evidence, approver=approver,
                written=False,
                reason="approval verified but no real approver to finalize — assign an approver, then approve")
        if not write:
            return CaptureResult(decision_id=record.id, verdict="approved",
                                 evidence=evidence, approver=approver, written=False,
                                 reason="evidence captured (write disabled)")
        updated = record.model_copy(update={"approver": approver})
        updated = transition(updated, "approved", date_decided=today, approval_evidence=[evidence])
        repo.write_decision(updated, body, writer=self.name, prompt_version=prompt_version,
                            model="(approval-capture)", input_hashes=[evidence.quote[:64] or "approval"],
                            note=f"approved via {evidence.type} evidence")
        return CaptureResult(decision_id=record.id, verdict="approved", evidence=evidence,
                             approver=approver, written=True, reason="ADR transitioned to approved")

    async def _judge(self, record: DecisionRecord, artifact_text: str):
        model = self.runtime.get_agent_config(self.name.lower()).get("model", _DEFAULT_MODEL)
        messages = [
            {"role": "system", "content": self.system_prompt},
            {"role": "user", "content": f"DECISION {record.id}: {record.title}\n\n{artifact_text}"},
        ]
        try:
            resp = await self.runtime.call_model(messages=messages, model=model,
                                                temperature=_TEMPERATURE, max_tokens=_MAX_TOKENS,
                                                agent=self.name)
            raw = self._parse_json(resp.get("content") or "")
        except Exception:
            raw = {}
        verdict: ApprovalVerdict = raw.get("verdict") if raw.get("verdict") in (
            "approved", "not_approved", "ambiguous") else "ambiguous"
        return verdict, (raw.get("quote") or ""), raw.get("approver_name"), raw.get("approver_role")

    @staticmethod
    def _quote_in(quote: str, haystack: str) -> bool:
        n = _norm(quote)
        return bool(n) and n in _norm(haystack)

    @staticmethod
    def _find_turn(quote: str, transcript: NormalizedTranscript):
        n = _norm(quote)
        if not n:
            return None
        for t in transcript.turns:
            if n in _norm(t.text):
                return t
        return None

    async def execute(self, task: str, context: AgentContext) -> AgentResult:
        return AgentResult(agent_name=self.name, status=AgentStatus.FAILED,
                           error="Use capture_from_email() / capture_from_meeting() directly with a decision_id")

    @staticmethod
    def _parse_json(content: str) -> dict[str, Any]:
        if not content:
            return {}
        try:
            start = content.index("{"); end = content.rindex("}") + 1
        except ValueError:
            return {}
        try:
            parsed = json.loads(content[start:end])
        except json.JSONDecodeError:
            return {}
        return parsed if isinstance(parsed, dict) else {}
