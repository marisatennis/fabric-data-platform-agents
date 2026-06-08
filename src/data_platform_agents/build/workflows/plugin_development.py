"""Plugin Development Workflow.

This workflow orchestrates the creation of new delta-gen plugins:
1. Understand requirements
2. Get architect review (optional)
3. Develop plugin
4. Write tests
5. Validate
6. Update ticket
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from ..agents import (
    ADOIntegrator,
    Architect,
    PipelineValidator,
    PluginDeveloper,
)
from ...core.base_agent import AgentContext
from .base import BaseWorkflow, WorkflowResult

if TYPE_CHECKING:
    from ...core.runtime import AgentRuntime


class PluginDevelopmentWorkflow(BaseWorkflow):
    """Workflow for developing new delta-gen plugins.

    Steps:
    1. Review requirements → Architect (optional)
    2. Develop plugin → PluginDeveloper
    3. Validate → PipelineValidator
    4. Update ticket → ADOIntegrator
    """

    name = "PluginDevelopmentWorkflow"
    description = "Develop new delta-gen plugins"
    max_iterations = 3

    def __init__(self, runtime: "AgentRuntime"):
        """Initialize the workflow with required agents."""
        super().__init__(runtime)

        self.architect = Architect(runtime)
        self.plugin_developer = PluginDeveloper(runtime)
        self.validator = PipelineValidator(runtime)
        self.ado_integrator = ADOIntegrator(runtime)

    async def execute(
        self,
        request: str,
        ticket_id: str | None = None,
        plugin_type: str = "stage",
        plugin_name: str | None = None,
        requirements: str | None = None,
        require_architect_review: bool = True,
        output_path: str | None = None,
        **kwargs: Any,
    ) -> WorkflowResult:
        """Execute the plugin development workflow.

        Args:
            request: Description of the plugin needed
            ticket_id: ADO ticket ID (optional)
            plugin_type: "column" or "stage"
            plugin_name: Desired plugin name
            requirements: Detailed requirements
            require_architect_review: Whether to require architect review
            output_path: Where to save the plugin code
            **kwargs: Additional parameters

        Returns:
            WorkflowResult with plugin code and tests
        """
        result = self._create_result("plugin_development")
        context = AgentContext(
            workflow_id=result.workflow_id,
            ticket_id=ticket_id,
        )

        # Add requirements context
        context = context.with_artifact("plugin_type", plugin_type)
        if plugin_name:
            context = context.with_artifact("plugin_name", plugin_name)
        if requirements:
            context = context.with_artifact("requirements", requirements)

        self.log.info(
            "starting_plugin_development",
            plugin_type=plugin_type,
            plugin_name=plugin_name,
        )

        try:
            # Step 1: Architect review (optional)
            if require_architect_review:
                step1 = self._add_step(result, "architect_review", "Architect")
                self.log.info("step_1_review")

                review_prompt = f"""Review the requirements for a new {plugin_type} plugin:

Plugin Name: {plugin_name or 'TBD'}
Type: {plugin_type}

Requirements:
{requirements or request}

Assess:
1. Is this the right approach?
2. Are there existing patterns to follow?
3. What edge cases should be handled?
4. Are there any concerns?
"""
                review_result = await self.architect.execute(review_prompt, context)
                self._complete_step(step1, review_result)

                if review_result.success:
                    context = context.with_artifact("architect_review", review_result.output)
                    result.artifacts["architect_review"] = review_result.output

            # Step 2: Develop plugin
            step2 = self._add_step(result, "develop_plugin", "PluginDeveloper")
            self.log.info("step_2_develop")

            # Load existing plugins for reference
            try:
                from ..tools.file_tools import read_file

                # Try to read existing plugins
                existing = read_file(
                    "datalake/libs/fabric_libs/deltagen_helpers/plugins/dq_plugins.py"
                )
                context = context.with_artifact("existing_plugins", existing)
            except FileNotFoundError:
                pass

            dev_prompt = f"""Create a {plugin_type} plugin:

Name: {plugin_name or 'generate appropriate name'}
Type: {plugin_type}

Requirements:
{requirements or request}

Please provide:
1. Complete plugin code with proper decorators
2. Unit tests
3. Example YAML configuration
"""
            if context.artifacts.get("architect_review"):
                dev_prompt += f"\n\nArchitect notes:\n{context.artifacts['architect_review']}"

            dev_result = await self.plugin_developer.execute(dev_prompt, context)
            self._complete_step(step2, dev_result)

            if not dev_result.success:
                return self._finalize_result(
                    result, False, f"Plugin development failed: {dev_result.error}"
                )

            result.artifacts["plugin_output"] = dev_result.output
            if dev_result.artifacts.get("plugin_code"):
                result.artifacts["plugin_code"] = dev_result.artifacts["plugin_code"]
            if dev_result.artifacts.get("test_code"):
                result.artifacts["test_code"] = dev_result.artifacts["test_code"]

            # Step 3: Validate (basic validation since we can't run Spark locally)
            step3 = self._add_step(result, "validate_plugin", "PipelineValidator")
            self.log.info("step_3_validate")

            validate_prompt = f"""Validate the plugin code for:
1. Correct decorator usage
2. Proper function signature
3. Required imports
4. Documentation

Plugin code:
{result.artifacts.get('plugin_code', dev_result.output)}
"""
            validate_result = await self.validator.execute(validate_prompt, context)
            self._complete_step(step3, validate_result)

            if validate_result.success:
                result.artifacts["validation_results"] = validate_result.output

            # Save plugin if output path provided
            if output_path and result.artifacts.get("plugin_code"):
                from ..tools.file_tools import write_file

                write_file(output_path, result.artifacts["plugin_code"])
                result.artifacts["output_path"] = output_path

            # Step 4: Update ticket
            if ticket_id:
                step4 = self._add_step(result, "update_ticket", "ADOIntegrator")
                self.log.info("step_4_update_ticket")

                ado_result = await self.ado_integrator.update_progress(
                    ticket_id=int(ticket_id),
                    status="Resolved",
                    completed_tasks=[
                        "Reviewed requirements",
                        "Developed plugin",
                        "Created unit tests",
                        "Validated code",
                    ],
                    in_progress_tasks=["Code review pending"],
                    artifacts=[output_path or "plugin code"],
                    context=context,
                )
                self._complete_step(step4, ado_result)

            return self._finalize_result(result, True)

        except Exception as e:
            self.log.error("workflow_error", error=str(e), exc_info=True)
            return self._finalize_result(result, False, str(e))
