"""Gap-analyst sub-agent (#55686).

After each ingestion cycle, identifies what's still missing for the current
phase (against the phase checklist) and drafts (a) the next-meeting agenda and
(b) follow-up emails to the relevant client contacts. **Hard-blocked from
sending** — every email is a draft for the consultant to review and send,
enforced via :class:`DraftsOnlyEmailPolicy`, not just prompt instruction. This
is where most of the billable-hour saving comes from.

Gap detection is deterministic (the phase checklist in code); the LLM only
drafts the human-facing agenda + emails from the detected gaps.
"""

from __future__ import annotations

import json
from typing import TYPE_CHECKING, Any

from ...core.base_agent import AgentContext, AgentResult, AgentStatus, BaseAgent
from ..guards import DraftsOnlyEmailPolicy
from ..repo import EngagementRepo
from ..schemas import Phase, RequirementsCatalog
from .gap_models import EmailDraft, Gap, GapReport

if TYPE_CHECKING:
    from ...core.runtime import AgentRuntime

PROMPT_VERSION = "discovery-gap-analyst/v1"
_DEFAULT_MODEL = "gpt-4o"
_TEMPERATURE = 0.3
_MAX_TOKENS = 4096

_PHASE_ORDER: tuple[Phase, ...] = (
    "use_case", "data_custodians", "sources_quality", "design_refinement", "locked",
)


def _phase_at_least(phase: Phase, minimum: Phase) -> bool:
    return _PHASE_ORDER.index(phase) >= _PHASE_ORDER.index(minimum)


def _is_tbd(owner) -> bool:
    return owner is None or (owner.name or "").strip().upper() == "TBD"


def detect_gaps(catalog: RequirementsCatalog, phase: Phase) -> list[Gap]:
    """Deterministic phase-checklist gap detection over the catalog."""
    gaps: list[Gap] = []
    live_stories = [s for s in catalog.user_stories if s.superseded_by is None]

    # use_case phase: need use cases with sponsors + stories
    for uc in catalog.use_cases:
        if _is_tbd(uc.sponsor):
            gaps.append(Gap(kind="missing_owner", item_ref=uc.id, severity="medium",
                            description=f"Use case {uc.id} '{uc.title}' has no sponsor assigned"))
        if not any(s.use_case == uc.id for s in live_stories):
            gaps.append(Gap(kind="no_user_stories", item_ref=uc.id, severity="low",
                            description=f"Use case {uc.id} '{uc.title}' has no user stories yet"))

    for s in live_stories:
        if _is_tbd(s.owner):
            gaps.append(Gap(kind="missing_owner", item_ref=s.id, severity="medium",
                            description=f"User story {s.id} has no owner: {s.story[:80]}"))
        if not s.linked_sources and _phase_at_least(phase, "sources_quality"):
            gaps.append(Gap(kind="unlinked_requirement", item_ref=s.id, severity="low",
                            description=f"User story {s.id} is not linked to any source system"))

    # data_custodians: sources need their three owners + access method
    if _phase_at_least(phase, "data_custodians"):
        if not catalog.sources:
            gaps.append(Gap(kind="missing_source_detail", severity="high",
                            description="No source systems captured yet for the data-custodians phase"))
        for src in catalog.sources:
            for role, owner in (("business", src.business_owner),
                                ("technical", src.technical_owner),
                                ("data", src.data_owner)):
                if _is_tbd(owner):
                    gaps.append(Gap(kind="missing_owner", item_ref=src.id, severity="medium",
                                    owner_name=None,
                                    description=f"Source {src.id} '{src.name}' has no {role} owner"))
            if not src.access_method:
                gaps.append(Gap(kind="missing_source_detail", item_ref=src.id, severity="medium",
                                description=f"Source {src.id} '{src.name}' has no access method recorded"))

    # sources_quality: each source should have DQ findings
    if _phase_at_least(phase, "sources_quality"):
        for src in catalog.sources:
            if not any(f.source_id == src.id for f in catalog.data_quality_findings):
                gaps.append(Gap(kind="missing_dq_findings", item_ref=src.id, severity="medium",
                                description=f"Source {src.id} '{src.name}' has no data-quality findings captured"))

    # design_refinement: facts / metrics / dimensions / NFRs
    if _phase_at_least(phase, "design_refinement"):
        if not catalog.facts:
            gaps.append(Gap(kind="missing_design", severity="high",
                            description="No facts/metrics defined for the design-refinement phase"))
        if not catalog.dimensions:
            gaps.append(Gap(kind="missing_design", severity="medium",
                            description="No conformed dimensions defined yet"))
        if not catalog.nfrs:
            gaps.append(Gap(kind="missing_design", severity="medium",
                            description="No non-functional requirements captured yet"))

    # cross-phase: open questions
    for q in catalog.open_questions:
        if q.status == "open":
            owner = q.owner
            gaps.append(Gap(kind="open_question", item_ref=q.id, severity="medium",
                            owner_name=(owner.name if owner else None),
                            owner_email=(owner.email if owner else None),
                            description=f"Open question {q.id}: {q.question}"))
    return gaps


class GapAnalyst(BaseAgent):
    """Detects phase gaps and drafts the next-meeting agenda + follow-up emails."""

    name = "DiscoveryGapAnalyst"
    description = "Finds what's missing for the current phase and drafts agenda + follow-up emails (never sends)."

    def __init__(self, runtime: "AgentRuntime") -> None:
        super().__init__(runtime)
        self._email_policy = DraftsOnlyEmailPolicy()

    @property
    def system_prompt(self) -> str:
        return """You are the Gap Analyst for a Fabric data-platform discovery engagement.

Given the current phase and a list of detected GAPS in the requirements catalog,
produce (a) a concise next-meeting agenda and (b) follow-up email drafts to the
client contacts who can close the gaps. Return ONLY JSON:
{"agenda_markdown":"## Agenda\\n1. ...",
 "emails":[{"to_name":"...","to_email":null,"subject":"...","body":"...","about_refs":["S-001"]}]}

- The agenda is grouped, specific, and references the catalog IDs.
- Draft ONE email per distinct owner/contact, chasing exactly their gaps; keep it
  short, polite, specific. These are DRAFTS the consultant will review and send —
  never address them as already sent.
- Ground everything in the gaps provided; invent nothing.
"""

    def _setup_tools(self) -> None:
        return None

    async def analyse(
        self,
        catalog: RequirementsCatalog,
        *,
        phase: Phase | None = None,
        prompt_version: str = PROMPT_VERSION,
    ) -> GapReport:
        ph = phase or catalog.frontmatter.phase
        gaps = detect_gaps(catalog, ph)
        report = GapReport(phase=ph, gaps=gaps)
        if not gaps:
            report.agenda_markdown = "## Agenda\n\nNo outstanding gaps for this phase."
            return report

        model = self.runtime.get_agent_config(self.name.lower()).get("model", _DEFAULT_MODEL)
        messages = [
            {"role": "system", "content": self.system_prompt},
            {"role": "user", "content": f"PHASE: {ph}\n\nGAPS:\n" + json.dumps(
                [g.model_dump(mode="json") for g in gaps], indent=2)},
        ]
        try:
            resp = await self.runtime.call_model(messages=messages, model=model,
                                                temperature=_TEMPERATURE, max_tokens=_MAX_TOKENS,
                                                agent=self.name)
            raw = self._parse_json(resp.get("content") or "")
        except Exception:
            raw = {}

        report.agenda_markdown = raw.get("agenda_markdown") or self._fallback_agenda(ph, gaps)
        for e in raw.get("emails", []) or []:
            try:
                draft = EmailDraft(**e)
            except Exception:
                continue
            # Hard guard: these may only ever be drafts. (Raises if anything
            # tried to mark them as a send.)
            self._email_policy.check(kind="draft", recipient=draft.to_email or draft.to_name,
                                     subject=draft.subject)
            report.email_drafts.append(draft)
        return report

    async def execute(self, task: str, context: AgentContext) -> AgentResult:
        catalog = context.artifacts.get("catalog")
        root = context.artifacts.get("repo_root")
        try:
            if root and not isinstance(catalog, RequirementsCatalog):
                catalog = EngagementRepo(root).read_catalog()
            if not isinstance(catalog, RequirementsCatalog):
                return AgentResult(agent_name=self.name, status=AgentStatus.FAILED,
                                   error="GapAnalyst requires a catalog or repo_root")
            report = await self.analyse(catalog, phase=context.metadata.get("phase"))
        except Exception as exc:
            return AgentResult(agent_name=self.name, status=AgentStatus.FAILED, error=str(exc))
        return AgentResult(agent_name=self.name, status=AgentStatus.COMPLETED,
                           output=report.model_dump(mode="json"),
                           artifacts={"gap_report": report})

    @staticmethod
    def _fallback_agenda(phase: Phase, gaps: list[Gap]) -> str:
        lines = [f"## Next-meeting agenda ({phase})", ""]
        for i, g in enumerate(gaps, 1):
            ref = f" [{g.item_ref}]" if g.item_ref else ""
            lines.append(f"{i}. {g.description}{ref}")
        return "\n".join(lines)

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
