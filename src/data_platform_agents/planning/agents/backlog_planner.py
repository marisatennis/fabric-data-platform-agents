"""Backlog planner sub-agent (Planning stage).

Turns the approved catalogue (+ mapping files) into a *proposed* ADO backlog. The
agent's ``execute`` only ever **proposes** — it never writes to ADO. Creation is a
separate, explicitly-approved call (:meth:`create_approved`), so the human
approval gate (website button / CLI) sits between proposal and creation.
"""

from __future__ import annotations

from typing import Any

from ...core.base_agent import AgentContext, AgentResult, AgentStatus, BaseAgent
from ...discovery.schemas import RequirementsCatalog
from ..ado import WorkItemCreator, create_backlog_in_ado
from ..planner import plan_backlog
from ..schemas import ProposedBacklog


class BacklogPlanner(BaseAgent):
    """Proposes an ADO backlog (Epic = data product → Feature → Task) from the catalogue."""

    name = "BacklogPlanner"
    description = (
        "Decomposes an approved requirements catalogue (+ logical model + mapping "
        "files) into a proposed ADO backlog — one epic per data product, with "
        "design/build/test features and per-table tasks. Proposes only; ADO work "
        "items are created separately, after human approval."
    )

    @property
    def system_prompt(self) -> str:
        return (
            "You are the Backlog Planning agent for a Fabric data-platform "
            "engagement. From the approved requirements catalogue and logical model "
            "you lay out the work as an ADO backlog: an epic per data product, "
            "features for the design, build, and test activities, and a task per "
            "table. You PROPOSE the backlog for human review — you never create "
            "work items in ADO until a person approves."
        )

    def _setup_tools(self) -> None:
        return None

    def plan(
        self,
        catalog: RequirementsCatalog,
        mapping_files: list | None = None,
        *,
        engagement: str | None = None,
    ) -> ProposedBacklog:
        """Produce the proposed backlog (deterministic; no ADO writes)."""
        return plan_backlog(catalog, mapping_files, engagement=engagement)

    def create_approved(
        self,
        backlog: ProposedBacklog,
        client: WorkItemCreator,
        *,
        area_path: str | None = None,
    ) -> dict[str, int]:
        """Create an APPROVED backlog in ADO. Call only after human approval."""
        return create_backlog_in_ado(backlog, client, area_path=area_path)

    async def execute(self, task: str, context: AgentContext) -> AgentResult:
        """BaseAgent entry point — proposes a backlog; never writes to ADO.

        Expects ``context.artifacts['catalog']`` (RequirementsCatalog). Optional
        ``['mapping_files']`` (from the Mapper) and ``metadata['engagement']``.
        """
        catalog = context.artifacts.get("catalog")
        if not isinstance(catalog, RequirementsCatalog):
            return AgentResult(
                agent_name=self.name,
                status=AgentStatus.FAILED,
                error="BacklogPlanner requires context.artifacts['catalog'] (RequirementsCatalog).",
            )

        backlog = self.plan(
            catalog,
            context.artifacts.get("mapping_files"),
            engagement=context.metadata.get("engagement"),
        )
        self.log.info("backlog_proposed", engagement=backlog.engagement, **backlog.counts())

        output: dict[str, Any] = {
            "engagement": backlog.engagement,
            "counts": backlog.counts(),
            "epics": [e.title for e in backlog.epics],
            "note": "proposed only — no ADO work items created until approved",
        }
        return AgentResult(
            agent_name=self.name,
            status=AgentStatus.COMPLETED,
            output=output,
            artifacts={"proposed_backlog": backlog},
        )
