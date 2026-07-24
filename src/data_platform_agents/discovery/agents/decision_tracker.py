"""Decision tracker sub-agent (#55683).

Manages the ADR lifecycle. Two responsibilities:

1. **Draft** proposed ADRs from the extractor's detected decisions (light LLM
   to write a clean title + Context/Decision/Consequences body), persisting
   them to ``03-decisions/records/`` via the engagement repo. Idempotent — a
   decision whose title already has an ADR is skipped.
2. **Advance** the lifecycle deterministically — approve / reject / supersede —
   delegating the rules to :mod:`.decision_lifecycle`. Submitting a proposal
   for approval emits an :class:`ApprovalRequest` (the trigger the
   approval-capture sub-agent #55688 will consume) without changing status.

A proposed ADR has no real approver yet, so it is drafted with a TBD approver
placeholder; the real :class:`DecisionApprover` is filled when approval is
captured. The schema requires an approver field, hence the placeholder rather
than ``None``.
"""

from __future__ import annotations

import json
import re
from collections.abc import Sequence
from datetime import date
from typing import TYPE_CHECKING, Any

from pydantic import BaseModel, ConfigDict, Field

from ...core.base_agent import AgentContext, AgentResult, AgentStatus, BaseAgent
from ..guards import GuardViolation
from ..repo import EngagementRepo
from ..schemas import (
    ApprovalEvidence,
    DecisionApprover,
    DecisionRecord,
    Owner,
)
from .decision_lifecycle import apply_supersession, transition
from .extraction import ExtractedDecision, ExtractionResult

if TYPE_CHECKING:
    from ...core.runtime import AgentRuntime

PROMPT_VERSION = "discovery-decision-tracker/v1"
_DEFAULT_MODEL = "gpt-4o"
_TEMPERATURE = 0.2
_MAX_TOKENS = 4096

#: Stand-in approver for a freshly proposed ADR (no approver decided yet). The
#: real one is set when approval is captured (#55688).
_PLACEHOLDER_APPROVER = DecisionApprover(name="TBD", role="business", email="tbd@tbd.tbd")


class ApprovalRequest(BaseModel):
    """Emitted when a proposed decision is submitted for approval — the trigger
    the approval-capture sub-agent (#55688) acts on."""

    model_config = ConfigDict(extra="ignore")

    decision_id: str
    title: str
    proposer: str


class DecisionTrackerReport(BaseModel):
    model_config = ConfigDict(extra="ignore")

    proposed: list[str] = Field(default_factory=list)       # new ADR ids
    skipped: list[str] = Field(default_factory=list)        # already-tracked titles
    approval_requests: list[ApprovalRequest] = Field(default_factory=list)

    def summary_line(self) -> str:
        return f"proposed={len(self.proposed)} skipped={len(self.skipped)}"


def _norm(text: str) -> str:
    return re.sub(r"\s+", " ", text or "").strip().casefold()


def _next_decision_id(existing: Sequence[DecisionRecord]) -> int:
    mx = 0
    pat = re.compile(r"^D-(\d+)$")
    for d in existing:
        m = pat.match(d.id)
        if m:
            mx = max(mx, int(m.group(1)))
    return mx + 1


class DecisionTracker(BaseAgent):
    """Drafts and advances ADRs over their lifecycle."""

    name = "DiscoveryDecisionTracker"
    description = "Drafts proposed ADRs from extracted decisions and manages their lifecycle."

    @property
    def system_prompt(self) -> str:
        return """You are the Decision Tracker for a Fabric data-platform engagement.

You are given decisions detected in a source artifact, plus the titles of ADRs
that ALREADY exist. For EACH input decision, draft a clean Architecture
Decision Record. Return ONLY JSON:
{"drafts":[{"index":0,"title":"<short imperative title>","body":"<markdown: ## Context / ## Decision / ## Consequences>","duplicate_of":null}]}

- `index` matches the input decision's position.
- `title` is concise and specific (e.g. "Use the CRM as system of record for client-adviser relationship").
- `duplicate_of`: if this decision is the SAME decision as one of the existing
  ADRs listed below (even if worded differently), set this to that existing
  ADR's exact title; otherwise null. This prevents duplicate ADRs across
  repeated ingests of the same meeting.
- `body` is short, factual markdown grounded ONLY in the decision text given —
  do not invent options or consequences that weren't stated; note where the
  decision is tentative. Keep it to a few sentences per section.
"""

    def _setup_tools(self) -> None:
        return None

    # --------------------------------------------------------------- drafting

    async def draft_from_extraction(
        self,
        extraction: ExtractionResult,
        *,
        repo: EngagementRepo,
        today: date,
        affects_by_summary: dict[str, list[str]] | None = None,
        prompt_version: str = PROMPT_VERSION,
        write: bool = True,
    ) -> DecisionTrackerReport:
        """Create proposed ADRs for the extraction's decisions (idempotent).

        Dedup is robust to the LLM rewording the summary into a different
        title: a decision is skipped if the model flags it ``duplicate_of`` an
        existing ADR, OR its *drafted title* matches an existing title, OR its
        raw summary does. ``affects_by_summary`` lets the caller (the workflow,
        which knows the catalog) link each ADR to the requirement IDs it
        affects.
        """
        report = DecisionTrackerReport()
        existing = repo.list_decisions()
        existing_titles = {_norm(d.title) for d in existing}
        affects_by_summary = affects_by_summary or {}

        # Cheap pre-filter: exact summary already a known title.
        todo: list[ExtractedDecision] = []
        for dec in extraction.decisions:
            if _norm(dec.summary) in existing_titles:
                report.skipped.append(dec.summary)
            else:
                todo.append(dec)
        if not todo:
            return report

        model = self.runtime.get_agent_config(self.name.lower()).get("model", _DEFAULT_MODEL)
        drafts = await self._draft_bodies(todo, model, existing_titles=sorted(existing_titles))

        next_n = _next_decision_id(existing)
        for i, dec in enumerate(todo):
            d = drafts.get(i, {})
            title = (d.get("title") or dec.summary).strip()
            ntitle = _norm(title)
            dup_flag = _norm(d.get("duplicate_of") or "")
            # Post-draft dedup — catches the cross-run case where the LLM title
            # differs from the original summary but matches an existing ADR.
            if (dup_flag and dup_flag in existing_titles) or ntitle in existing_titles:
                report.skipped.append(dec.summary)
                continue
            body = d.get("body") or self._fallback_body(dec)
            record = DecisionRecord(
                id=f"D-{next_n:04d}",
                title=title,
                template_version="0.1",
                status="proposed",
                date_proposed=today,
                proposer=Owner(name=(dec.decided_by or "TBD"), role="proposer"),
                approver=_PLACEHOLDER_APPROVER,
                affects_requirements=affects_by_summary.get(dec.summary, []),
            )
            next_n += 1
            if write:
                repo.write_decision(
                    record, body, writer=self.name, prompt_version=prompt_version,
                    model=model, input_hashes=[self._hash(extraction)],
                    note=f"proposed from extraction {extraction.artifact_ref}",
                )
            existing_titles.add(ntitle)  # dedup repeats within this same batch
            report.proposed.append(record.id)
        return report

    # --------------------------------------------------------------- lifecycle

    def approve(
        self, decision_id: str, *, repo: EngagementRepo,
        approval_evidence: Sequence[ApprovalEvidence], date_decided: date,
        approver: DecisionApprover | None = None, prompt_version: str = PROMPT_VERSION,
    ) -> DecisionRecord:
        record, body = repo.read_decision(decision_id)
        if approver is not None:
            record = record.model_copy(update={"approver": approver})
        # Defensibility: an approved ADR must name a real approver, not the
        # proposed-state placeholder — "who approved this?" is the point.
        if record.approver.name == _PLACEHOLDER_APPROVER.name:
            raise GuardViolation(
                f"Decision {decision_id}: cannot approve with a placeholder "
                f"approver — pass the real DecisionApprover who signed off"
            )
        record = transition(record, "approved", date_decided=date_decided,
                            approval_evidence=list(approval_evidence))
        self._persist(repo, record, body, prompt_version, note="approved")
        return record

    def reject(self, decision_id: str, *, repo: EngagementRepo,
               prompt_version: str = PROMPT_VERSION) -> DecisionRecord:
        record, body = repo.read_decision(decision_id)
        record = transition(record, "rejected")
        self._persist(repo, record, body, prompt_version, note="rejected")
        return record

    def supersede(self, old_id: str, new_id: str, *, repo: EngagementRepo,
                  date_decided: date | None = None,
                  prompt_version: str = PROMPT_VERSION) -> DecisionRecord:
        """Retire ``old_id`` in favour of ``new_id`` (which must already exist).
        Cascades: marks old superseded and points new.supersedes at old."""
        old, old_body = repo.read_decision(old_id)
        new, new_body = repo.read_decision(new_id)  # ensure it exists
        old = apply_supersession(old, new_id, date_decided=date_decided)
        self._persist(repo, old, old_body, prompt_version, note=f"superseded by {new_id}")
        if new.supersedes != old_id:
            new = new.model_copy(update={"supersedes": old_id})
            self._persist(repo, new, new_body, prompt_version, note=f"supersedes {old_id}")
        return old

    def request_approval(self, decision_id: str, *, repo: EngagementRepo) -> ApprovalRequest:
        """Emit the approval-capture trigger for a proposed decision. Does not
        change status — approval-capture (#55688) gathers the evidence, then
        :meth:`approve` is called."""
        record, _ = repo.read_decision(decision_id)
        return ApprovalRequest(decision_id=record.id, title=record.title,
                               proposer=record.proposer.name)

    async def execute(self, task: str, context: AgentContext) -> AgentResult:
        """BaseAgent entry — drafts proposed ADRs from an extraction.
        Expects artifacts['extraction_result'] and artifacts['repo_root'],
        metadata['today'] (ISO date) optional."""
        extraction = context.artifacts.get("extraction_result")
        root = context.artifacts.get("repo_root")
        if not isinstance(extraction, ExtractionResult) or not root:
            return AgentResult(agent_name=self.name, status=AgentStatus.FAILED,
                               error="DecisionTracker requires artifacts['extraction_result'] and ['repo_root']")
        today_iso = context.metadata.get("today")
        today = date.fromisoformat(today_iso) if today_iso else date.today()
        try:
            repo = EngagementRepo(root)
            report = await self.draft_from_extraction(extraction, repo=repo, today=today)
        except Exception as exc:  # EngagementRepoError, GuardViolation, etc.
            return AgentResult(agent_name=self.name, status=AgentStatus.FAILED, error=str(exc))
        return AgentResult(agent_name=self.name, status=AgentStatus.COMPLETED,
                           output=report.model_dump(mode="json"),
                           artifacts={"decision_tracker_report": report})

    # --------------------------------------------------------------- internals

    async def _draft_bodies(
        self, decisions: list[ExtractedDecision], model: str,
        *, existing_titles: list[str] | None = None,
    ) -> dict[int, dict]:
        payload = [{"index": i, "summary": d.summary, "chosen": d.chosen,
                    "options_considered": d.options_considered, "decided_by": d.decided_by}
                   for i, d in enumerate(decisions)]
        user = "Existing ADR titles:\n" + json.dumps(existing_titles or [], indent=2)
        user += "\n\nDraft ADRs for these decisions:\n" + json.dumps(payload, indent=2)
        messages = [
            {"role": "system", "content": self.system_prompt},
            {"role": "user", "content": user},
        ]
        try:
            resp = await self.runtime.call_model(messages=messages, model=model,
                                                 temperature=_TEMPERATURE, max_tokens=_MAX_TOKENS,
                                                 agent=self.name)
            raw = self._parse_json(resp.get("content") or "")
        except Exception:
            raw = {}
        out: dict[int, dict] = {}
        for d in raw.get("drafts", []) or []:
            if isinstance(d, dict) and isinstance(d.get("index"), int):
                out[d["index"]] = d
        return out

    @staticmethod
    def _fallback_body(dec: ExtractedDecision) -> str:
        parts = ["## Context", "Captured from a discovery artifact.", "",
                 "## Decision", dec.summary]
        if dec.chosen:
            parts += ["", f"Chosen: {dec.chosen}"]
        if dec.options_considered:
            parts += ["", "## Options considered", *[f"- {o}" for o in dec.options_considered]]
        return "\n".join(parts)

    def _persist(self, repo: EngagementRepo, record: DecisionRecord, body: str,
                 prompt_version: str, *, note: str) -> None:
        # Lifecycle transitions are deterministic — no LLM — but the write
        # metadata policy still wants a non-empty model, so record that.
        repo.write_decision(record, body, writer=self.name, prompt_version=prompt_version,
                            model="(deterministic-lifecycle)", input_hashes=["lifecycle"], note=note)

    @staticmethod
    def _hash(extraction: ExtractionResult) -> str:
        import hashlib
        blob = json.dumps(extraction.model_dump(mode="json"), sort_keys=True)
        return hashlib.sha256(blob.encode("utf-8")).hexdigest()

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
