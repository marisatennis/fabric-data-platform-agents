"""LLM judgement for final catalogue consolidation; deterministic application."""

from __future__ import annotations

import hashlib
import json
from typing import TYPE_CHECKING

from ...core.base_agent import AgentContext, AgentResult, AgentStatus, BaseAgent
from ..repo import EngagementRepo
from ..schemas import RequirementsCatalog
from .consolidation import (
    ConsolidationGroup, ConsolidationPlan, ConsolidationReport, apply_consolidation,
)

if TYPE_CHECKING:
    from ...core.runtime import AgentRuntime

PROMPT_VERSION = "discovery-catalog-consolidator/v1"


class CatalogConsolidator(BaseAgent):
    name = "DiscoveryCatalogConsolidator"
    description = "Proposes conservative final semantic groups for the guarded catalogue merger."

    @property
    def system_prompt(self) -> str:
        return """You are the final requirements-catalogue consolidation reviewer.

For USE CASES, group supporting sub-capabilities under the broader client-facing
capability they enable. A metric definition, channel slice, dimensional model,
go-live activity, reconciliation rule or legacy-retirement activity is usually
not a separate use case when it exists only to deliver a broader analytics or
operational outcome. Choose a canonical title broad enough to contain members.

For STORIES, group only items that represent the SAME user outcome. The
canonical story must fully subsume every member. Do not group two stories merely
because they share a stakeholder, source, metric or vocabulary.
Do not merge contradictory requirements. Do not include confirmed or approved
members: those require human approval. Prefer the broader business outcome as
canonical; technical rules (metric formula, SLA, retention, data quality,
grain, dimension, ingestion cadence) should not remain separate user stories
when they only implement that canonical outcome.

Return JSON only:
{"use_case_groups":[{"canonical_id":"UC-001","member_ids":["UC-002"],"rationale":"..."}],
 "story_groups":[{"canonical_id":"US-001","member_ids":["US-002"],"rationale":"..."}]}
Use [] when no merge is defensible. Never invent IDs."""

    def _setup_tools(self) -> None:
        return None

    async def execute(self, task: str, context: AgentContext) -> AgentResult:
        catalog = context.artifacts.get("catalog")
        if not isinstance(catalog, RequirementsCatalog):
            return AgentResult(agent_name=self.name, status=AgentStatus.FAILED,
                               error="CatalogConsolidator requires artifacts['catalog']")
        try:
            updated, report = await self.consolidate(catalog)
        except Exception as exc:
            return AgentResult(agent_name=self.name, status=AgentStatus.FAILED,
                               error=str(exc))
        return AgentResult(agent_name=self.name, status=AgentStatus.COMPLETED,
                           output=report.model_dump(mode="json"),
                           artifacts={"catalog": updated, "consolidation_report": report})

    async def consolidate(
        self, catalog: RequirementsCatalog, *, repo: EngagementRepo | None = None,
    ) -> tuple[RequirementsCatalog, ConsolidationReport]:
        model = self.runtime.get_agent_config(self.name.lower()).get(
            "model", "claude-opus-4-7")
        response = await self.runtime.call_model(
            messages=[{"role": "system", "content": self.system_prompt},
                      {"role": "user", "content": self._render(catalog)}],
            model=model, temperature=0.1, max_tokens=8192, agent=self.name,
        )
        plan = self._parse(response.get("content") or "")
        updated, report = apply_consolidation(catalog, plan)
        if repo is not None and report.wrote_anything:
            digest = hashlib.sha256(
                json.dumps(catalog.model_dump(mode="json"), sort_keys=True).encode()
            ).hexdigest()
            repo.write_catalog(
                updated, writer=self.name, prompt_version=PROMPT_VERSION,
                model=model, input_hashes=[digest],
                note=(f"use_cases={len(report.superseded_use_cases)} "
                      f"stories={len(report.superseded_stories)} "
                      f"rejected={len(report.rejected)}"),
            )
        return updated, report

    @staticmethod
    def _render(catalog: RequirementsCatalog) -> str:
        live_ucs = [u for u in catalog.use_cases if u.superseded_by is None]
        live_stories = [s for s in catalog.user_stories if s.superseded_by is None]
        return json.dumps({
            "use_cases": [{"id": u.id, "title": u.title, "status": u.status}
                          for u in live_ucs],
            "stories": [{"id": s.id, "story": s.story, "use_case": s.use_case,
                         "status": s.status} for s in live_stories],
        }, indent=2)

    @staticmethod
    def _parse(content: str) -> ConsolidationPlan:
        try:
            raw = json.loads(content[content.index("{"):content.rindex("}") + 1])
        except (ValueError, json.JSONDecodeError) as exc:
            raise ValueError("consolidator returned no parseable JSON") from exc
        plan = ConsolidationPlan()
        for raw_group in raw.get("use_case_groups", []) or []:
            try:
                plan.use_case_groups.append(ConsolidationGroup(**raw_group))
            except Exception:
                continue
        for raw_group in raw.get("story_groups", []) or []:
            try:
                plan.story_groups.append(ConsolidationGroup(**raw_group))
            except Exception:
                continue
        return plan
