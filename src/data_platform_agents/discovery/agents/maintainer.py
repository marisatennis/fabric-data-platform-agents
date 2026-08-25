"""Catalog maintainer sub-agent (#55684).

Takes an :class:`~.extraction.ExtractionResult` and writes it into the
engagement's requirements catalog. The LLM does one job — *classify* each
extracted item against the current catalog (new / duplicate / refines /
withdraws / contradicts) and shape it into a proposal with a best-effort
owner. The deterministic :func:`~.catalog_merge.apply_proposals` then enforces
every precision guarantee (preserve approved, idempotency, supersede-not-
delete, flag contradictions/withdrawals, schema gate). See
``docs/catalog-maintainer-design-55684.md``.

Provider-agnostic via the shared runtime.
"""

from __future__ import annotations

import hashlib
import json
from typing import TYPE_CHECKING, Any

from ...core.base_agent import AgentContext, AgentResult, AgentStatus, BaseAgent
from ..repo import EngagementRepo
from ..repo.repo import EngagementRepoError
from ..schemas import RequirementsCatalog
from .catalog_merge import apply_proposals, apply_structural_items
from .catalog_models import (
    CatalogProposals,
    DecisionProposal,
    MaintainerReport,
    OpenQuestionProposal,
    RequirementProposal,
)
from .extraction import ExtractionResult

if TYPE_CHECKING:
    from ...core.runtime import AgentRuntime

PROMPT_VERSION = "discovery-catalog-maintainer/v1"
_DEFAULT_MODEL = "gpt-4o"
_TEMPERATURE = 0.1
_MAX_TOKENS = 8192


class CatalogMaintainer(BaseAgent):
    """Maps extraction output into catalog proposals and applies them."""

    name = "DiscoveryCatalogMaintainer"
    description = (
        "Writes extraction output into the requirements catalog: classifies each "
        "item against the current catalog, then applies it with high precision."
    )

    @property
    def system_prompt(self) -> str:
        return """You are the Catalog Maintainer for a Fabric data-platform engagement.

You are given (a) the CURRENT requirements catalog (its live items, with IDs)
and (b) freshly EXTRACTED items from one source artifact. Your job is to turn
the extracted items into catalog PROPOSALS, classifying each against the
current catalog. You never rewrite the catalog yourself — a deterministic
engine applies your proposals safely.

## Classify every proposal (the `classification` field)
- "new"         — nothing like it is in the current catalog.
- "duplicate"   — already present; set target_id to the existing item's ID.
- "refines"     — a better/changed version of an existing item; set target_id.
                  Use this when the new artifact sharpens or updates a prior
                  requirement (this is how we avoid stale requirements).
- "withdraws"   — the artifact retracts an existing item; set target_id.
- "contradicts" — conflicts with an existing item; set target_id. Do NOT try to
                  resolve it — flag it.
Always set target_id when it is not "new".

## Mapping
- stated/implied requirements -> `requirements` (as user stories). Give each a
  short `use_case_title` grouping it under a business use case. Fill
  `owner_name`/`owner_role` from the artifact when a person clearly owns it
  (e.g. the speaker who asked for it); leave null if genuinely unknown.
  Carry the citation through unchanged. For implied items include the
  inference_rationale.
  A user story represents a distinct BUSINESS capability or outcome, not one
  technical rule per source field. Prefer an existing use case title whenever
  the new item contributes to that same outcome. A sharper detail of an
  existing story is `refines`; a restatement is `duplicate`. Do not mint a new
  use case for a metric definition, SLA, retention rule, source issue, model
  grain, dimension, ingestion cadence, governance ceremony or implementation
  constraint: those belong to the typed catalog_items already handled by the
  deterministic maintainer. When an extracted requirement merely restates one
  of those typed items, omit it from `requirements` rather than duplicating it
  as a user story.
- open questions -> `open_questions`. Carry the citation; set blocking/phase.
- decisions -> `decisions`. Set decision_state to "agreed" only if the artifact
  shows actual agreement; use "proposed" or "deferred" otherwise. Carry the
  citation. IMPORTANT: if a decision removes, drops, or de-scopes an existing
  requirement, list that requirement's ID(s) in `removes_requirement_ids` (look
  them up in the CURRENT CATALOG above) so the stale requirement gets retired —
  do NOT leave a requirement live that a decision has removed.

## Output
Return ONLY JSON, no prose:
{
  "requirements": [{"classification":"new","target_id":null,"kind":"stated","story":"...","use_case_title":"...","owner_name":null,"owner_role":null,"inference_rationale":null,"confidence":0.0,"citation":{...}}],
  "open_questions": [{"classification":"new","target_id":null,"question":"...","blocking":false,"suggested_phase":null,"confidence":0.0,"citation":{...}}],
  "decisions": [{"classification":"new","target_id":null,"title":"...","decision_state":"agreed","summary":"...","decided_by":null,"removes_requirement_ids":[],"confidence":0.0,"citation":{...}}]
}
Citations must be copied verbatim from the extracted item.
"""

    def _setup_tools(self) -> None:
        return None

    # --------------------------------------------------------------- public API

    async def maintain(
        self,
        extraction: ExtractionResult,
        *,
        repo: EngagementRepo | None = None,
        catalog: RequirementsCatalog | None = None,
        prompt_version: str = PROMPT_VERSION,
        write: bool = True,
    ) -> tuple[RequirementsCatalog, MaintainerReport]:
        """Apply an extraction result to the catalog.

        Provide either ``repo`` (the catalog is read from / written to it) or
        ``catalog`` (operated on in-memory, nothing written). With ``repo`` and
        ``write=True`` the updated catalog is persisted via
        ``repo.write_catalog`` with reproducibility metadata.
        """
        existing = self._load_catalog(repo, catalog)
        model = self.runtime.get_agent_config(self.name.lower()).get("model", _DEFAULT_MODEL)

        messages = [
            {"role": "system", "content": self.system_prompt},
            {"role": "user", "content": self._render(existing, extraction)},
        ]
        response = await self.runtime.call_model(
            messages=messages, model=model,
            temperature=_TEMPERATURE, max_tokens=_MAX_TOKENS,
            agent=self.name,
        )
        proposals = self._parse_proposals(response.get("content") or "")
        proposals = self._guard_target_ids(proposals, existing)
        # decision_log_index is a projection of the ADR records (the decision
        # tracker owns decisions) — never an independent allocation. When a repo
        # is available, regenerate the index from its ADRs.
        decision_records = repo.list_decisions() if repo is not None else None
        updated, report = apply_proposals(existing, proposals, decision_records=decision_records)
        updated, report = apply_structural_items(updated, extraction.catalog_items, report=report)

        if repo is not None and write and (report.wrote_anything or decision_records):
            repo.write_catalog(
                updated,
                writer=self.name,
                prompt_version=prompt_version,
                model=model,
                input_hashes=[self._extraction_hash(extraction)],
                note=report.summary_line(),
            )
        return updated, report

    @staticmethod
    def _guard_target_ids(
        proposals: CatalogProposals,
        catalog: RequirementsCatalog,
    ) -> CatalogProposals:
        """Reject model classifications that point outside the live catalogue."""
        live_ids = {
            story.id for story in catalog.user_stories
            if story.superseded_by is None
        }
        proposals.requirements = [
            proposal
            for proposal in proposals.requirements
            if proposal.classification == "new"
            or (
                proposal.target_id is not None
                and proposal.target_id in live_ids
            )
        ]
        return proposals

    async def execute(self, task: str, context: AgentContext) -> AgentResult:
        """BaseAgent entry. Expects in context:
            artifacts["extraction_result"] -> ExtractionResult
            artifacts["repo_root"]         -> str (engagement repo root), optional
        """
        extraction = context.artifacts.get("extraction_result")
        if not isinstance(extraction, ExtractionResult):
            return AgentResult(agent_name=self.name, status=AgentStatus.FAILED,
                               error="CatalogMaintainer requires context.artifacts['extraction_result']")
        repo = None
        root = context.artifacts.get("repo_root")
        if root:
            try:
                repo = EngagementRepo(root)
            except EngagementRepoError as exc:
                return AgentResult(agent_name=self.name, status=AgentStatus.FAILED, error=str(exc))
        try:
            updated, report = await self.maintain(extraction, repo=repo)
        except Exception as exc:  # MergeError, etc.
            return AgentResult(agent_name=self.name, status=AgentStatus.FAILED, error=str(exc))

        return AgentResult(
            agent_name=self.name, status=AgentStatus.COMPLETED,
            output=report.model_dump(mode="json"),
            artifacts={"catalog": updated, "maintainer_report": report},
        )

    # --------------------------------------------------------------- internals

    @staticmethod
    def _load_catalog(
        repo: EngagementRepo | None, catalog: RequirementsCatalog | None
    ) -> RequirementsCatalog:
        if catalog is not None:
            return catalog
        if repo is not None:
            try:
                return repo.read_catalog()
            except EngagementRepoError:
                raise  # caller decides; an engagement repo should be scaffolded first
        raise ValueError("maintain() needs either a repo or a catalog")

    @staticmethod
    def _extraction_hash(extraction: ExtractionResult) -> str:
        blob = json.dumps(extraction.model_dump(mode="json"), sort_keys=True)
        return hashlib.sha256(blob.encode("utf-8")).hexdigest()

    def _render(self, catalog: RequirementsCatalog, extraction: ExtractionResult) -> str:
        lines = ["# CURRENT CATALOG (live items — use these IDs as target_id)"]
        live_stories = [s for s in catalog.user_stories if s.superseded_by is None]
        uc_titles = {u.id: u.title for u in catalog.use_cases}
        if live_stories:
            for s in live_stories:
                uc = uc_titles.get(s.use_case, s.use_case)
                lines.append(f"- {s.id} [{s.status}] (use case: {uc}): {s.story}")
        else:
            lines.append("- (no user stories yet)")
        if catalog.open_questions:
            lines.append("## open questions")
            for q in catalog.open_questions:
                lines.append(f"- {q.id} [{q.status}]: {q.question}")
        if catalog.decision_log_index:
            lines.append("## decisions")
            for d in catalog.decision_log_index:
                lines.append(f"- {d.id} [{d.status}]: {d.title}")

        lines.append("\n# EXTRACTED ITEMS (turn these into classified proposals)")
        lines.append(json.dumps({
            "stated_requirements": [i.model_dump(mode="json") for i in extraction.stated_requirements],
            "implied_requirements": [i.model_dump(mode="json") for i in extraction.implied_requirements],
            "decisions": [i.model_dump(mode="json") for i in extraction.decisions],
            "open_questions": [i.model_dump(mode="json") for i in extraction.open_questions],
            "catalog_items": [i.model_dump(mode="json") for i in extraction.catalog_items],
        }, indent=2))
        return "\n".join(lines)

    def _parse_proposals(self, content: str) -> CatalogProposals:
        """Parse the model's JSON into CatalogProposals, validating each item
        leniently — a malformed proposal is dropped, not fatal."""
        raw = self._parse_json(content)
        out = CatalogProposals()
        for entry in raw.get("requirements", []) or []:
            try:
                out.requirements.append(RequirementProposal(**entry))
            except Exception:
                continue
        for entry in raw.get("open_questions", []) or []:
            try:
                out.open_questions.append(OpenQuestionProposal(**entry))
            except Exception:
                continue
        for entry in raw.get("decisions", []) or []:
            try:
                out.decisions.append(DecisionProposal(**entry))
            except Exception:
                continue
        return out

    @staticmethod
    def _parse_json(content: str) -> dict[str, Any]:
        if not content:
            return {}
        try:
            start = content.index("{")
            end = content.rindex("}") + 1
        except ValueError:
            return {}
        try:
            parsed = json.loads(content[start:end])
        except json.JSONDecodeError:
            return {}
        return parsed if isinstance(parsed, dict) else {}
