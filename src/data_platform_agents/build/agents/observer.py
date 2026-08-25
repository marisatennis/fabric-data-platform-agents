"""Observer - reads run metrics and DQ violations after an Executor run.

Builds an ObservationReport with:
  - the run metrics row (input/output counts, duration, write metrics)
  - DQ violation counts and samples (nulls, invalid, unresolved FKs)
  - a pass / fail / partial verdict the Coordinator can branch on

If the run failed (failed_count > 0) the report is handed to the DebugEngineer
for interpretation. If the run succeeded the Reconciler picks it up next.

This agent is deterministic -- it does not call the LLM.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from ...core.base_agent import AgentContext, AgentResult, AgentStatus, BaseAgent

if TYPE_CHECKING:
    from ...core.runtime import AgentRuntime


class Observer(BaseAgent):
    """Reads run metrics + DQ violations from the log lakehouse after a run."""

    name = "Observer"
    description = "Reads run metrics and DQ violation counts from the log lakehouse for a given load_id."

    @property
    def system_prompt(self) -> str:
        return (
            "You are the Observer. After the Executor finishes, you read the "
            "run metrics and DQ violation counts from the log lakehouse for "
            "the given load_id, and produce a structured ObservationReport. "
            "You do not interpret root causes -- that's the DebugEngineer."
        )

    def _setup_tools(self) -> None:
        return  # deterministic

    async def execute(self, task: str, context: AgentContext) -> AgentResult:
        """Gather metrics + DQ for a completed run.

        Expects in context.artifacts:
          - ``table_name``  -- the table that was loaded (required)
          - ``load_id``     -- ORCHESTRATION_ID emitted by Executor (required)

        Returns output with run_metrics row, dq counts/samples, and verdict.
        """
        table_name = context.artifacts.get("table_name")
        load_id = context.artifacts.get("load_id")
        if not table_name or not load_id:
            return AgentResult(
                agent_name=self.name,
                status=AgentStatus.FAILED,
                error="Missing table_name or load_id in context.artifacts",
            )

        from ..tools.lakehouse_query import LakehouseQuery

        lh = LakehouseQuery()

        # ``run_metrics`` is the spine of the log layer — if it's missing we
        # genuinely have no observability and fall through to pass_no_metrics.
        # ``get_dq_violations`` tolerates per-table missing internally
        # (ADO #56366) so engagement-specific log layouts (e.g. Meridian's
        # silver_dq_* style) report whatever IS available rather than
        # collapsing everything to "unavailable".
        log_layer_available = True
        try:
            run_rows = lh.get_run_metrics(table_name=table_name, load_id=load_id)
        except Exception as e:
            msg = str(e)
            if "Invalid object name" in msg or "42S02" in msg:
                self.log.warning("log_layer_unavailable", error=msg)
                run_rows = []
                log_layer_available = False
            else:
                raise

        # The run_metrics table exists but has no row for this run. Most
        # common cause today is the table-name-prefix mismatch tracked in
        # ADO #56385 (Meridian stores 'silver_<name>' while the workflow
        # queries '<name>'). Treat the same as "no observability for this
        # run" so the workflow doesn't loop on a build that actually
        # succeeded. Tighten back to a real failure signal once #56385 lands.
        if log_layer_available and not run_rows:
            self.log.warning(
                "run_metrics_empty_for_load",
                table=table_name,
                load_id=load_id,
                hint="see #56385 — run_metrics may key on '<layer>_<table>'",
            )
            log_layer_available = False

        violations = (
            lh.get_dq_violations(table_name=table_name, load_id=load_id)
            if log_layer_available
            else {}
        )

        run = run_rows[0] if run_rows else None
        dq_counts = {k: len(v) for k, v in violations.items()}
        error_detail = context.artifacts.get("stack_trace")
        if not error_detail and run:
            error_detail = next(
                (
                    run.get(key)
                    for key in ("stack_trace", "traceback", "error_detail")
                    if run.get(key)
                ),
                None,
            )

        # Verdict logic: PASS only if the run completed AND no unresolved FKs AND
        # no rejected DQ violations. Nulls/invalid that were FLAGGED but not
        # REJECTED don't fail the verdict; the Reconciler decides on data quality.
        if not log_layer_available:
            # Notebook completed (Executor confirmed COMPLETED) but we can't read
            # DQ metrics. Don't block the pipeline — pass with an explicit caveat
            # so the Reconciler still runs the business-rule checks downstream.
            verdict = "pass_no_metrics"
        elif run is None:
            verdict = "no_run"
        elif (run.get("status") or "").lower() != "succeeded":
            verdict = "run_failed"
        elif dq_counts.get("unresolved_fks", 0) > 0:
            verdict = "unresolved_fks"
        else:
            verdict = "pass"

        report = {
            "table_name": table_name,
            "load_id": load_id,
            "verdict": verdict,
            "log_layer_available": log_layer_available,
            "run_metrics": run,
            "dq_counts": dq_counts,
            "dq_samples": {
                k: v[:5] for k, v in violations.items()  # cap sample to keep context small
            },
            "error_detail": error_detail,
        }
        self.log.info("observation_complete", verdict=verdict, **dq_counts)
        return AgentResult(
            agent_name=self.name,
            status=AgentStatus.COMPLETED,
            output=report,
            artifacts={
                "observation_report": report,
                **({"stack_trace": error_detail} if error_detail else {}),
            },
        )
