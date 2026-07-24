"""Contradiction finder sub-agent (#55685).

Compares newly extracted items against existing catalog state (and against each
other) to surface genuine contradictions — questionnaire-vs-transcript,
transcript-vs-transcript across meetings, requirement-vs-approved-decision. It
NEVER resolves a contradiction: each is emitted as an open question (status
``open``) carrying both conflicting sources. Resolution is always a human's
call (mirrors the ContradictionResolutionPolicy guard).

The catalog maintainer (#55684) already flags *structural* clashes during a
write; this agent does the deeper *semantic* cross-artifact comparison.
"""

from __future__ import annotations

import json
import re
from typing import TYPE_CHECKING, Any

from ...core.base_agent import AgentContext, AgentResult, AgentStatus, BaseAgent
from ..repo import EngagementRepo
from ..schemas import OpenQuestion, RequirementsCatalog
from .contradiction_models import (
    ConflictSide,
    ContradictionFinding,
    ContradictionReport,
)
from .extraction import ExtractionResult

if TYPE_CHECKING:
    from ...core.runtime import AgentRuntime

PROMPT_VERSION = "discovery-contradiction-finder/v1"
_DEFAULT_MODEL = "gpt-4o"
_TEMPERATURE = 0.1
_MAX_TOKENS = 6144

_WS_RE = re.compile(r"\s+")


def _norm(text: str) -> str:
    return _WS_RE.sub(" ", text or "").strip().casefold()


class ContradictionFinder(BaseAgent):
    """Surfaces cross-artifact contradictions as open questions (never resolves)."""

    name = "DiscoveryContradictionFinder"
    description = "Finds contradictions between new extraction and catalog state; emits open questions."

    @property
    def system_prompt(self) -> str:
        return """You are the Contradiction Finder for a Fabric data-platform engagement.

You are given (a) the CURRENT catalog (live requirements, approved decisions,
existing open questions) and (b) freshly EXTRACTED items from a new artifact.
Find GENUINE contradictions — statements that cannot both be true — between the
new items and the catalog, or among the new items. This is the moment a
consultant must engage, so precision matters: do NOT report mere differences,
elaborations, or refinements; only real conflicts.

Kinds to look for:
- questionnaire-vs-transcript / transcript-vs-transcript: the client said X in
  one place and not-X in another.
- requirement-vs-approved-decision: a new requirement conflicts with a decision
  already APPROVED — HIGH severity.
- requirement-vs-requirement: two requirements that can't both hold.

You NEVER resolve a contradiction. For each, produce a neutral open question and
attach BOTH sides with their source. Return ONLY JSON:
{"findings":[{
  "kind":"requirement-vs-approved-decision",
  "question":"<neutral question for the consultant>",
  "severity":"high",
  "suggested_phase":null,
  "confidence":0.0,
  "side_a":{"description":"...","citation":{...}|null,"catalog_ref":"US-003|D-0001|null"},
  "side_b":{"description":"...","citation":{...}|null,"catalog_ref":null}
}]}
For a side that comes from a new extracted item, copy its citation verbatim into
`citation`. For a side that is an existing catalog item, put its ID in
`catalog_ref`. If there are no genuine contradictions, return {"findings":[]}.
"""

    def _setup_tools(self) -> None:
        return None

    # --------------------------------------------------------------- public API

    async def find(
        self,
        extraction: ExtractionResult,
        *,
        catalog: RequirementsCatalog,
        repo: EngagementRepo | None = None,
        prompt_version: str = PROMPT_VERSION,
        write: bool = True,
    ) -> tuple[RequirementsCatalog, ContradictionReport]:
        """Find contradictions and emit them as open questions on the catalog.

        Returns the (possibly updated) catalog and a report. Only ever appends
        open questions — never modifies or resolves anything else.
        """
        report = ContradictionReport()
        model = self.runtime.get_agent_config(self.name.lower()).get("model", _DEFAULT_MODEL)
        messages = [
            {"role": "system", "content": self.system_prompt},
            {"role": "user", "content": self._render(catalog, extraction)},
        ]
        resp = await self.runtime.call_model(messages=messages, model=model,
                                            temperature=_TEMPERATURE, max_tokens=_MAX_TOKENS,
                                            agent=self.name)
        report.findings = self._parse_findings(resp.get("content") or "", report)

        updated = catalog.model_copy(deep=True)
        open_questions = {_norm(q.question) for q in updated.open_questions if q.status == "open"}
        next_n = self._next_oq(updated)

        for f in report.findings:
            if _norm(f.question) in open_questions:
                report.skipped_existing.append(f.question)
                continue
            oq = OpenQuestion(
                id=f"OQ-{next_n:03d}",
                question=f.question,
                surfaced_from=self._render_sides(f),
                phase_to_resolve_in=f.suggested_phase or updated.frontmatter.phase,
                status="open",
            )
            updated.open_questions.append(oq)
            open_questions.add(_norm(f.question))
            report.open_questions_added.append(oq.id)
            next_n += 1

        if repo is not None and write and report.open_questions_added:
            repo.write_catalog(
                updated, writer=self.name, prompt_version=prompt_version, model=model,
                input_hashes=[self._hash(extraction)], note=report.summary_line(),
            )
        return updated, report

    async def execute(self, task: str, context: AgentContext) -> AgentResult:
        extraction = context.artifacts.get("extraction_result")
        if not isinstance(extraction, ExtractionResult):
            return AgentResult(agent_name=self.name, status=AgentStatus.FAILED,
                               error="ContradictionFinder requires artifacts['extraction_result']")
        catalog = context.artifacts.get("catalog")
        repo = None
        root = context.artifacts.get("repo_root")
        try:
            if root:
                repo = EngagementRepo(root)
                catalog = catalog or repo.read_catalog()
            if not isinstance(catalog, RequirementsCatalog):
                return AgentResult(agent_name=self.name, status=AgentStatus.FAILED,
                                   error="ContradictionFinder requires a catalog or repo_root")
            updated, report = await self.find(extraction, catalog=catalog, repo=repo)
        except Exception as exc:
            return AgentResult(agent_name=self.name, status=AgentStatus.FAILED, error=str(exc))
        return AgentResult(agent_name=self.name, status=AgentStatus.COMPLETED,
                           output=report.model_dump(mode="json"),
                           artifacts={"catalog": updated, "contradiction_report": report})

    # --------------------------------------------------------------- internals

    def _render(self, catalog: RequirementsCatalog, extraction: ExtractionResult) -> str:
        lines = ["# CURRENT CATALOG"]
        live = [s for s in catalog.user_stories if s.superseded_by is None]
        lines.append("## live requirements")
        for s in live:
            lines.append(f"- {s.id} [{s.status}]: {s.story}")
        approved = [d for d in catalog.decision_log_index if d.status == "approved"]
        lines.append("## approved decisions")
        for d in approved or []:
            lines.append(f"- {d.id}: {d.title}")
        if not approved:
            lines.append("- (none)")
        lines.append("## existing open questions")
        for q in catalog.open_questions:
            if q.status == "open":
                lines.append(f"- {q.id}: {q.question}")

        lines.append("\n# NEW EXTRACTED ITEMS")
        lines.append(json.dumps({
            "stated_requirements": [i.model_dump(mode="json") for i in extraction.stated_requirements],
            "implied_requirements": [i.model_dump(mode="json") for i in extraction.implied_requirements],
            "decisions": [i.model_dump(mode="json") for i in extraction.decisions],
            "open_questions": [i.model_dump(mode="json") for i in extraction.open_questions],
        }, indent=2))
        return "\n".join(lines)

    @staticmethod
    def _render_sides(f: ContradictionFinding) -> str:
        def side(s: ConflictSide) -> str:
            src = s.catalog_ref or ""
            if s.citation is not None:
                c = s.citation
                if c.type == "transcript":
                    src = f"transcript {c.sharepoint_url} @ {c.timestamp}: {c.quote!r}"
                elif c.type == "email":
                    src = f"email {c.message_id}: {c.quote!r}"
                elif c.type == "questionnaire":
                    src = f"questionnaire {c.ref}"
                elif c.type == "reference":
                    src = f"reference {c.document_id}: {c.quote!r}"
            return f"{s.description} [{src or 'no source'}]"
        return f"CONTRADICTION ({f.kind}, severity={f.severity}): A) {side(f.side_a)}  ⟷  B) {side(f.side_b)}"

    def _parse_findings(self, content: str, report: ContradictionReport) -> list[ContradictionFinding]:
        raw = self._parse_json(content)
        out: list[ContradictionFinding] = []
        for entry in raw.get("findings", []) or []:
            try:
                out.append(ContradictionFinding(**entry))
            except Exception as exc:
                report.dropped.append(str(exc)[:120])
        return out

    @staticmethod
    def _next_oq(catalog: RequirementsCatalog) -> int:
        mx = 0
        pat = re.compile(r"^OQ-(\d+)$")
        for q in catalog.open_questions:
            m = pat.match(q.id)
            if m:
                mx = max(mx, int(m.group(1)))
        return mx + 1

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
