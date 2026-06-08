"""Bug Fix Workflow.

This workflow orchestrates the analysis and fix of pipeline failures:
1. Analyze the error
2. Identify root cause
3. Generate fix
4. Validate fix
5. Update ticket
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from ..agents import (
    ADOIntegrator,
    ConfigGenerator,
    DebugEngineer,
    PipelineValidator,
    PluginDeveloper,
)
from ...core.base_agent import AgentContext
from .base import BaseWorkflow, WorkflowResult, WorkflowStatus

if TYPE_CHECKING:
    from ...core.runtime import AgentRuntime


class BugFixWorkflow(BaseWorkflow):
    """Workflow for fixing pipeline bugs and failures.

    Steps:
    1. Analyze error → DebugEngineer
    2. Generate fix → ConfigGenerator or PluginDeveloper
    3. Validate fix → PipelineValidator
    4. Update ticket → ADOIntegrator
    """

    name = "BugFixWorkflow"
    description = "Analyze and fix pipeline failures"
    max_iterations = 3

    def __init__(self, runtime: "AgentRuntime"):
        """Initialize the workflow with required agents."""
        super().__init__(runtime)

        self.debug_engineer = DebugEngineer(runtime)
        self.config_generator = ConfigGenerator(runtime)
        self.plugin_developer = PluginDeveloper(runtime)
        self.validator = PipelineValidator(runtime)
        self.ado_integrator = ADOIntegrator(runtime)

    async def execute(
        self,
        request: str,
        ticket_id: str | None = None,
        error_message: str | None = None,
        stack_trace: str | None = None,
        yaml_path: str | None = None,
        notebook_run_id: str | None = None,
        **kwargs: Any,
    ) -> WorkflowResult:
        """Execute the bug fix workflow.

        Args:
            request: Description of the bug/failure
            ticket_id: ADO ticket ID (optional)
            error_message: Error message from the failure
            stack_trace: Stack trace if available
            yaml_path: Path to the YAML config (if config-related)
            notebook_run_id: Notebook run ID (if notebook failure)
            **kwargs: Additional parameters

        Returns:
            WorkflowResult with fix details
        """
        result = self._create_result("bug_fix")
        context = AgentContext(
            workflow_id=result.workflow_id,
            ticket_id=ticket_id,
        )

        # Add error context
        if error_message:
            context = context.with_artifact("error_message", error_message)
        if stack_trace:
            context = context.with_artifact("stack_trace", stack_trace)
        if yaml_path:
            from ..tools.file_tools import read_file

            try:
                yaml_content = read_file(yaml_path)
                context = context.with_artifact("yaml_config", yaml_content)
                context = context.with_artifact("yaml_path", yaml_path)
            except FileNotFoundError:
                pass

        self.log.info(
            "starting_bug_fix",
            ticket_id=ticket_id,
            has_error=bool(error_message),
        )

        try:
            # Step 1: Analyze error
            step1 = self._add_step(result, "analyze_error", "DebugEngineer")
            self.log.info("step_1_analyze")

            if notebook_run_id:
                analyze_result = await self.debug_engineer.analyze_notebook_failure(
                    run_id=notebook_run_id,
                    yaml_path=yaml_path,
                    context=context,
                )
            else:
                analyze_result = await self.debug_engineer.execute(
                    f"Analyze this error: {request}\n\nError: {error_message}",
                    context,
                )

            self._complete_step(step1, analyze_result)

            if not analyze_result.success:
                return self._finalize_result(
                    result, False, f"Analysis failed: {analyze_result.error}"
                )

            analysis = analyze_result.output
            result.artifacts["analysis"] = analysis

            # Determine fix approach
            fix_agent = "ConfigGenerator"  # Default
            if isinstance(analysis, dict):
                affected_component = analysis.get("root_cause", {}).get(
                    "affected_component", "config"
                )
                if affected_component == "plugin":
                    fix_agent = "PluginDeveloper"

                context = context.with_artifact("analysis", analysis)
                fixes = analysis.get("fixes", [])
                context = context.with_artifact("fixes", fixes)

            # Step 2: Generate fix
            step2 = self._add_step(result, "generate_fix", fix_agent)
            self.log.info("step_2_fix", agent=fix_agent)

            if fix_agent == "PluginDeveloper":
                fix_result = await self.plugin_developer.execute(
                    f"Create or fix plugin based on analysis: {analysis}",
                    context,
                )
            else:
                fix_result = await self.config_generator.execute(
                    f"Apply fixes to YAML configuration: {analysis}",
                    context,
                )

            self._complete_step(step2, fix_result)

            if not fix_result.success:
                return self._finalize_result(
                    result, False, f"Fix generation failed: {fix_result.error}"
                )

            result.artifacts["fix"] = fix_result.output
            if fix_result.artifacts.get("yaml_config"):
                result.artifacts["fixed_yaml"] = fix_result.artifacts["yaml_config"]

            # Step 3: Validate fix
            step3 = self._add_step(result, "validate_fix", "PipelineValidator")
            self.log.info("step_3_validate")

            if fix_result.artifacts.get("yaml_config"):
                validate_result = await self.validator.validate_yaml_config(
                    yaml_content=fix_result.artifacts["yaml_config"],
                    validation_level="schema",
                    context=context,
                )
            else:
                validate_result = await self.validator.execute(
                    "Validate the fix",
                    context,
                )

            self._complete_step(step3, validate_result)

            if not validate_result.success:
                result.artifacts["validation_failed"] = True
                result.artifacts["validation_errors"] = validate_result.error
                # Still complete but mark as needing manual review
                self.log.warning("fix_validation_failed", error=validate_result.error)

            # Step 4: Update ticket
            # Only call ADO update_progress when ticket_id is a numeric ADO
            # work-item ID. String/synthetic IDs (e.g. "MANUAL-0", a UUID,
            # or an empty value) are valid workflow inputs — used for local
            # runs without a real ticket — but ADO's REST endpoint rejects
            # non-numeric IDs. Matches the isdigit() guard used elsewhere in
            # ado_integrator.py. (ADO #55656)
            if ticket_id and str(ticket_id).strip().isdigit():
                step4 = self._add_step(result, "update_ticket", "ADOIntegrator")
                self.log.info("step_4_update_ticket")

                status = "Resolved" if validate_result.success else "In Progress"
                completed_tasks = ["Analyzed error", "Identified root cause", "Generated fix"]
                in_progress = []

                if not validate_result.success:
                    in_progress = ["Manual validation required"]

                ado_result = await self.ado_integrator.update_progress(
                    ticket_id=int(ticket_id),
                    status=status,
                    completed_tasks=completed_tasks,
                    in_progress_tasks=in_progress,
                    artifacts=list(result.artifacts.keys()),
                    context=context,
                )
                self._complete_step(step4, ado_result)
            elif ticket_id:
                self.log.info(
                    "skipping_ado_update_non_numeric_ticket",
                    ticket_id=ticket_id,
                    reason="ADO REST API requires numeric work-item IDs",
                )

            return self._finalize_result(result, True)

        except Exception as e:
            self.log.error("workflow_error", error=str(e), exc_info=True)
            return self._finalize_result(result, False, str(e))
