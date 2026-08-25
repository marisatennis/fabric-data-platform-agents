"""discovery_intake workflow (#55689).

Deterministic orchestration of one ingestion event (a transcript landed, an
email forwarded, a questionnaire response submitted) through the discovery
sub-agents, against a single engagement repo:

    normalize → extract → contradiction-find → catalog-maintain →
    decision-track → sync-decision-index → gap-analyse

Design notes:
- **Order matters.** Contradiction-find runs on the *pre-maintain* catalog so
  it compares the new extraction against the established state. Maintain then
  writes the new requirements/OQs. Decision-track writes ADRs. A final
  decision-index sync regenerates ``decision_log_index`` from the ADRs (the
  index is a projection — see #55683/#55684), which is why it must run *after*
  the tracker.
- **De-scoping is surfaced, not auto-applied.** A decision that de-scopes a
  live requirement is surfaced by the contradiction finder as an open question
  for the consultant — we don't silently retire it. The
  ``retire_requirements_for_decision`` primitive is the human-confirmed action,
  not part of the automatic flow (defensible-log philosophy: agent flags,
  human decides).
- **No multi-write transactionality yet** (#56371): stages write as they go;
  on a stage failure the run records it and stops, leaving prior writes in
  place. The write log + git history are the forensic trail.

Each agent reads its own model from the runtime config; the workflow only
sequences them and aggregates a structured :class:`IntakeRunSummary`.
"""

from __future__ import annotations

from datetime import date
from typing import TYPE_CHECKING, Literal

import structlog
from pydantic import BaseModel, ConfigDict, Field

from ...core.trace_context import trace_step
from ..agents import (
    CatalogMaintainer,
    ContradictionFinder,
    DiscoveryExtractor,
    DecisionTracker,
    GapAnalyst,
    apply_proposals,
)
from ..agents.catalog_models import CatalogProposals
from ..normalizers import email as email_norm
from ..normalizers import questionnaire as questionnaire_norm
from ..normalizers import transcript as transcript_norm
from ..repo import EngagementRepo

if TYPE_CHECKING:
    from ...core.runtime import AgentRuntime

ArtifactKind = Literal["transcript", "email", "questionnaire"]
StageStatus = Literal["ok", "failed", "skipped"]

PROMPT_VERSION = "discovery-intake/v1"

logger = structlog.get_logger()


class StageResult(BaseModel):
    model_config = ConfigDict(extra="ignore")

    name: str
    status: StageStatus = "ok"
    detail: str = ""
    #: The stage ran cleanly but emitted nothing (#58346). Not a failure — an
    #: artifact really can carry no decisions — but it must be visible rather
    #: than hiding inside a green run. ``status`` stays in its existing
    #: three-value vocabulary so run reports and the dashboard keep parsing.
    empty: bool = False


class IntakeRunSummary(BaseModel):
    """Structured summary of one intake run — what was ingested and what each
    stage did. ``ok`` is True only if every executed stage succeeded."""

    model_config = ConfigDict(extra="ignore")

    engagement_id: str
    artifact_kind: ArtifactKind
    artifact_ref: str
    stages: list[StageResult] = Field(default_factory=list)
    # headline counts
    extracted: int = 0
    requirements_added: int = 0
    decisions_proposed: int = 0
    contradictions_open_questions: int = 0
    gaps_found: int = 0
    email_drafts: int = 0
    error: str | None = None

    @property
    def ok(self) -> bool:
        return self.error is None and all(s.status != "failed" for s in self.stages)

    @property
    def starved_stages(self) -> list[str]:
        """Stages that succeeded while emitting nothing (#58346).

        Non-fatal by design — one email genuinely may contain no decisions —
        but the run report and the operator need to see it. A whole intake
        where every stage is starved is the signature of a broken upstream
        handoff, and that used to look identical to a clean run.
        """
        return [s.name for s in self.stages if s.empty]

    def _stage(self, name: str, status: StageStatus = "ok", detail: str = "",
               emitted: int | None = None) -> None:
        """Record a stage. ``emitted`` is the item count the stage produced;
        pass it for stages where zero output is meaningful, and the stage is
        flagged empty (and logged) when it is zero."""
        empty = emitted == 0 and status == "ok"
        if empty:
            logger.warning("stage_emitted_nothing", stage=name,
                           artifact=self.artifact_ref, engagement=self.engagement_id)
        self.stages.append(
            StageResult(name=name, status=status, detail=detail, empty=empty))


class DiscoveryIntakeWorkflow:
    """Chains the discovery sub-agents over one ingestion event."""

    def __init__(self, runtime: "AgentRuntime") -> None:
        self.runtime = runtime
        self.extractor = DiscoveryExtractor(runtime)
        self.contradiction = ContradictionFinder(runtime)
        self.maintainer = CatalogMaintainer(runtime)
        self.tracker = DecisionTracker(runtime)
        self.gap_analyst = GapAnalyst(runtime)

    async def run(
        self,
        *,
        raw: str | bytes,
        kind: ArtifactKind,
        repo: EngagementRepo,
        engagement_id: str,
        artifact_ref: str,
        today: date,
    ) -> IntakeRunSummary:
        """Ingest one artifact. Every LLM call inside is attributed to its
        stage and agent for the conversation trace (``core/trace_context``)."""
        with trace_step(artifact=artifact_ref.rsplit("/", 1)[-1]):
            return await self._run(
                raw=raw, kind=kind, repo=repo, engagement_id=engagement_id,
                artifact_ref=artifact_ref, today=today)

    async def _run(
        self,
        *,
        raw: str | bytes,
        kind: ArtifactKind,
        repo: EngagementRepo,
        engagement_id: str,
        artifact_ref: str,
        today: date,
    ) -> IntakeRunSummary:
        summary = IntakeRunSummary(
            engagement_id=engagement_id, artifact_kind=kind, artifact_ref=artifact_ref)

        # 1. normalize (deterministic)
        try:
            artifact = self._normalize(raw, kind, artifact_ref)
            summary._stage("normalize")
        except Exception as exc:
            summary._stage("normalize", "failed", str(exc))
            summary.error = f"normalize: {exc}"
            return summary

        # 2. extract
        try:
            # Feed the extractor the live catalogue so it can classify a
            # semantic restatement against an existing story (#58929), inside the
            # trace-attributed extract stage (#58346/trace_context).
            try:
                live_catalog = repo.read_catalog()
            except Exception:
                live_catalog = None  # reported by contradiction-find after extraction
            with trace_step(stage="extract", agent=self.extractor.name):
                extraction = await self.extractor.extract(
                    artifact, engagement_id=engagement_id, artifact_ref=artifact_ref,
                    catalog=live_catalog)
            summary.extracted = extraction.emitted_count
            # `emitted` is passed only for the stages where zero output is
            # genuinely suspicious. Zero contradictions or zero gaps is good
            # news; zero *extractions* means the artifact yielded nothing, and
            # zero *catalogue additions* is the exact signature of A1 (#58344),
            # where the maintainer silently dropped every structural section.
            # Flagging the healthy-zero stages too would make the warning noise
            # and nobody would read it.
            summary._stage("extract", detail=f"{extraction.emitted_count} cited items, "
                                              f"{len(extraction.dropped)} dropped",
                           emitted=extraction.emitted_count)
        except Exception as exc:
            summary._stage("extract", "failed", str(exc))
            summary.error = f"extract: {exc}"
            return summary

        # 3. contradiction-find (against the pre-maintain catalog)
        try:
            with trace_step(stage="contradiction-find", agent=self.contradiction.name):
                _, contra = await self.contradiction.find(
                    extraction, catalog=repo.read_catalog(), repo=repo)
            summary.contradictions_open_questions = len(contra.open_questions_added)
            summary._stage("contradiction-find",
                           detail=f"{len(contra.findings)} contradictions, "
                                  f"{len(contra.open_questions_added)} open questions added")
        except Exception as exc:
            summary._stage("contradiction-find", "failed", str(exc))
            summary.error = f"contradiction-find: {exc}"
            return summary

        # 4. catalog-maintain
        try:
            with trace_step(stage="catalog-maintain", agent=self.maintainer.name):
                _, maint = await self.maintainer.maintain(extraction, repo=repo)
            summary.requirements_added = len([a for a in maint.added if a.startswith("US-")])
            summary._stage("catalog-maintain", detail=maint.summary_line(),
                           emitted=len(maint.added))
        except Exception as exc:
            summary._stage("catalog-maintain", "failed", str(exc))
            summary.error = f"catalog-maintain: {exc}"
            return summary

        # 5. decision-track
        try:
            with trace_step(stage="decision-track", agent=self.tracker.name):
                dec = await self.tracker.draft_from_extraction(
                    extraction, repo=repo, today=today)
            summary.decisions_proposed = len(dec.proposed)
            summary._stage("decision-track", detail=dec.summary_line())
        except Exception as exc:
            summary._stage("decision-track", "failed", str(exc))
            summary.error = f"decision-track: {exc}"
            return summary

        # 6. sync decision-index from the ADRs the tracker just wrote
        try:
            cat = repo.read_catalog()
            synced, _ = apply_proposals(
                cat, CatalogProposals(), decision_records=repo.list_decisions())
            repo.write_catalog(synced, writer="DiscoveryIntakeWorkflow",
                               prompt_version=PROMPT_VERSION, model="(deterministic)",
                               input_hashes=["decision-index-sync"], note="decision-index sync")
            summary._stage("sync-decision-index",
                           detail=f"{len(synced.decision_log_index)} index rows")
        except Exception as exc:
            summary._stage("sync-decision-index", "failed", str(exc))
            summary.error = f"sync-decision-index: {exc}"
            return summary

        # 7. gap-analyse (read-only — produces agenda + draft emails)
        try:
            with trace_step(stage="gap-analyse", agent=self.gap_analyst.name):
                gap = await self.gap_analyst.analyse(repo.read_catalog())
            summary.gaps_found = len(gap.gaps)
            summary.email_drafts = len(gap.email_drafts)
            summary._stage("gap-analyse",
                           detail=f"{len(gap.gaps)} gaps, {len(gap.email_drafts)} email drafts")
        except Exception as exc:
            summary._stage("gap-analyse", "failed", str(exc))
            summary.error = f"gap-analyse: {exc}"
            return summary

        return summary

    # --------------------------------------------------------------- normalize

    @staticmethod
    def _normalize(raw: str | bytes, kind: ArtifactKind, artifact_ref: str):
        if kind == "transcript":
            text = raw.decode("utf-8") if isinstance(raw, bytes) else raw
            return transcript_norm.parse(text, source_path=artifact_ref)
        if kind == "email":
            data = raw.encode("utf-8") if isinstance(raw, str) else raw
            return email_norm.parse(data)
        if kind == "questionnaire":
            text = raw.decode("utf-8") if isinstance(raw, bytes) else raw
            return questionnaire_norm.parse(text)
        raise ValueError(f"unsupported artifact kind: {kind!r}")
