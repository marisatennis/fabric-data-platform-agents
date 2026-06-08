"""Reconciler - runs the spec-driven assertions against the gold lakehouse.

Spec is discovered from one of three sources, in priority order:
  1. ADO ticket attachment named ``recon-spec.yaml``
  2. repo file at ``design/reconciliation/<table>.yaml``
  3. control table row in ``control.reconciliation_specs``

The agent reports back which source it used and the per-assertion result.

This agent is deterministic -- it does not call the LLM. The spec source
is one of the four locked design decisions; the agent just walks the
search order.
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import TYPE_CHECKING, Any

from ...core.base_agent import AgentContext, AgentResult, AgentStatus, BaseAgent

if TYPE_CHECKING:
    from ...core.runtime import AgentRuntime


class Reconciler(BaseAgent):
    """Runs spec-based reconciliation assertions against a gold lakehouse table."""

    name = "Reconciler"
    description = "Loads a reconciliation spec (from ticket > repo > control table) and runs the assertions against the gold lakehouse."

    @property
    def system_prompt(self) -> str:
        return (
            "You are the Reconciler. After the Observer reports a successful "
            "run, you load the reconciliation spec for the table from the "
            "highest-priority source available (ticket > repo > control "
            "table) and run every assertion in it against the gold lakehouse. "
            "You report which spec source you used and the per-assertion "
            "pass/fail. You do not generate specs."
        )

    def _setup_tools(self) -> None:
        return  # deterministic

    async def execute(self, task: str, context: AgentContext) -> AgentResult:
        """Discover spec, run assertions, return ReconciliationReport.

        Expects in context.artifacts:
          - ``table_name``  -- e.g. "d_contact" (required)
          - ``repo_path``   -- path to the data platform repo on disk (required for source 2)
        Optionally:
          - ``ticket_recon_yaml`` -- raw YAML string from the ticket attachment
            (the ADOIntegrator extracts this before invoking)
        """
        table_name = context.artifacts.get("table_name")
        repo_path = context.artifacts.get("repo_path")
        if not table_name:
            return AgentResult(
                agent_name=self.name,
                status=AgentStatus.FAILED,
                error="Missing context.artifacts['table_name']",
            )

        from ..tools.lakehouse_query import LakehouseQuery
        from ..tools.reconciliation import ReconciliationSpec, run_reconciliation

        # ---- Discover spec (locked priority order) ----
        spec_yaml: str | None = None
        spec_source = ""

        ticket_yaml = context.artifacts.get("ticket_recon_yaml")
        if ticket_yaml:
            spec_yaml = ticket_yaml
            spec_source = "ticket"

        if spec_yaml is None and repo_path:
            candidate = Path(repo_path) / "design" / "reconciliation" / f"{table_name}.yaml"
            if candidate.is_file():
                spec_yaml = candidate.read_text()
                spec_source = "repo"

        lh = LakehouseQuery()
        if spec_yaml is None:
            # The control.reconciliation_specs table may not exist (e.g. demo /
            # single-tenant setups). Treat its absence as "no spec here".
            try:
                rows = lh.query(
                    "SELECT spec_yaml FROM control.reconciliation_specs WHERE table_name = ?",
                    (table_name,),
                )
                if rows:
                    spec_yaml = rows[0]["spec_yaml"]
                    spec_source = "control_table"
            except Exception as e:
                msg = str(e)
                if "Invalid object name" in msg or "42S02" in msg:
                    self.log.warning("recon_control_table_unavailable", error=msg)
                else:
                    raise

        if spec_yaml is None:
            # No reconciliation spec exists for this table anywhere. That's
            # legitimate — not every table has a business reconciliation spec.
            # Skip (don't block the pipeline); the table was already validated
            # and the run observed. A spec can be added later to enforce checks.
            self.log.info("reconcile_skipped_no_spec", table=table_name)
            skip = {
                "spec_source": "none",
                "passed": True,
                "skipped": True,
                "reason": "no reconciliation spec found (ticket/repo/control)",
            }
            return AgentResult(
                agent_name=self.name,
                status=AgentStatus.COMPLETED,
                output=skip,
                artifacts={"reconciliation_report": skip},
            )

        spec = ReconciliationSpec.from_yaml(spec_yaml)
        report = run_reconciliation(spec, lh, spec_source=spec_source)

        self.log.info(
            "reconciliation_done",
            table=table_name,
            spec_source=spec_source,
            passed=report.passed,
            failed=report.failed_count,
        )
        return AgentResult(
            agent_name=self.name,
            status=AgentStatus.COMPLETED if report.passed else AgentStatus.FAILED,
            output={
                "spec_source": spec_source,
                "passed": report.passed,
                "failed_count": report.failed_count,
                "results": [
                    {
                        "name": r.name,
                        "passed": r.passed,
                        "expected": r.expected,
                        "actual": r.actual,
                        "detail": r.detail,
                    }
                    for r in report.results
                ],
                "summary": report.to_summary(),
            },
            artifacts={"reconciliation_report": report},
        )
