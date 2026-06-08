"""New Table Implementation Workflow.

This workflow orchestrates the creation of a new table from a mapping file:
1. Parse the mapping file
2. Optionally get architect review
3. Generate YAML configuration
4. Validate the configuration
5. Update ADO ticket
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from ..agents import (
    ADOIntegrator,
    Architect,
    ConfigGenerator,
    DebugEngineer,
    MappingParser,
    PipelineValidator,
)
from ...core.base_agent import AgentContext
from .base import BaseWorkflow, WorkflowResult, WorkflowStatus

if TYPE_CHECKING:
    from ...core.runtime import AgentRuntime


class NewTableWorkflow(BaseWorkflow):
    """Workflow for implementing a new table from a mapping file.

    Steps:
    1. Parse mapping file → MappingParser
    2. Review design (optional) → Architect
    3. Generate YAML → ConfigGenerator
    4. Validate → PipelineValidator
    5. Fix issues (if any) → ConfigGenerator/DebugEngineer
    6. Update ticket → ADOIntegrator
    """

    name = "NewTableWorkflow"
    description = "Implement a new table from mapping file"
    max_iterations = 5

    def __init__(self, runtime: "AgentRuntime"):
        """Initialize the workflow with all required agents."""
        super().__init__(runtime)

        # Initialize agents
        self.mapping_parser = MappingParser(runtime)
        self.architect = Architect(runtime)
        self.config_generator = ConfigGenerator(runtime)
        self.validator = PipelineValidator(runtime)
        self.debug_engineer = DebugEngineer(runtime)
        self.ado_integrator = ADOIntegrator(runtime)

    async def execute(
        self,
        request: str,
        ticket_id: str | None = None,
        mapping_file: str | None = None,
        require_architect_review: bool = False,
        validation_level: str = "schema",
        output_path: str | None = None,
        **kwargs: Any,
    ) -> WorkflowResult:
        """Execute the new table workflow.

        Args:
            request: Description of the table to implement
            ticket_id: ADO ticket ID (optional)
            mapping_file: Path to the mapping MD file
            require_architect_review: Whether to require architect review
            validation_level: Validation depth (syntax_only, schema, full)
            output_path: Where to save the generated YAML
            **kwargs: Additional parameters

        Returns:
            WorkflowResult with generated YAML and validation status
        """
        result = self._create_result("new_table")
        context = AgentContext(
            workflow_id=result.workflow_id,
            ticket_id=ticket_id,
        )

        self.log.info(
            "starting_workflow",
            mapping_file=mapping_file,
            ticket_id=ticket_id,
        )

        try:
            # Step 1: Parse mapping file
            step1 = self._add_step(result, "parse_mapping", "MappingParser")
            self.log.info("step_1_parsing", mapping_file=mapping_file)

            if mapping_file:
                parse_result = await self.mapping_parser.parse_file(mapping_file, context)
            else:
                parse_result = await self.mapping_parser.execute(request, context)

            self._complete_step(step1, parse_result)

            if not parse_result.success:
                return self._finalize_result(
                    result, False, f"Failed to parse mapping: {parse_result.error}"
                )

            mapping_spec = parse_result.artifacts.get("mapping_spec", parse_result.output)
            context = context.with_artifact("mapping_spec", mapping_spec)
            result.artifacts["mapping_spec"] = mapping_spec

            # Step 2: Architect review (optional)
            if require_architect_review:
                step2 = self._add_step(result, "architect_review", "Architect")
                self.log.info("step_2_review")

                review_result = await self.architect.execute(
                    f"Review the mapping design for: {mapping_file or request}",
                    context,
                )
                self._complete_step(step2, review_result)

                if review_result.success:
                    review_output = review_result.output
                    if isinstance(review_output, dict):
                        assessment = review_output.get("assessment", "approve")
                        if assessment == "major_redesign":
                            return self._finalize_result(
                                result,
                                False,
                                f"Architect requires major redesign: {review_output.get('issues', [])}",
                            )
                        context = context.with_artifact("architect_review", review_output)
                        result.artifacts["architect_review"] = review_output

            # Step 3: Generate YAML configuration
            step3 = self._add_step(result, "generate_yaml", "ConfigGenerator")
            self.log.info("step_3_generate")

            generate_result = await self.config_generator.generate_from_spec(
                mapping_spec=mapping_spec,
                context=context,
            )
            self._complete_step(step3, generate_result)

            if not generate_result.success:
                return self._finalize_result(
                    result, False, f"Failed to generate YAML: {generate_result.error}"
                )

            yaml_config = generate_result.artifacts.get("yaml_config", generate_result.output)
            context = context.with_artifact("yaml_config", yaml_config)
            result.artifacts["yaml_config"] = yaml_config

            # Step 4: Validate configuration (with retry loop)
            validation_passed = False
            iteration = 0

            while not validation_passed and iteration < self.max_iterations:
                # --- Guards: token/wall-clock budget + stall detector ----------
                guard_reason = self._check_guards(latest_artifact=yaml_config)
                if guard_reason:
                    self.log.warning("workflow_aborted_by_guard", reason=guard_reason)
                    return self._finalize_result(
                        result, False, f"Aborted by guard: {guard_reason}"
                    )

                iteration += 1
                context.iteration = iteration

                step4 = self._add_step(
                    result, f"validate_yaml_iter{iteration}", "PipelineValidator"
                )
                self.log.info("step_4_validate", iteration=iteration)

                validate_result = await self.validator.validate_yaml_config(
                    yaml_content=yaml_config,
                    validation_level=validation_level,
                    context=context,
                )
                self._complete_step(step4, validate_result)

                if validate_result.success:
                    validation_output = validate_result.output
                    if isinstance(validation_output, dict):
                        overall_status = validation_output.get("overall_status", "pass")
                        if overall_status == "pass":
                            validation_passed = True
                            result.artifacts["validation_results"] = validation_output
                            break
                        else:
                            # Validation failed, try to fix
                            errors = validation_output.get("summary", {}).get(
                                "blocking_issues", []
                            )
                            context = context.with_artifact("validation_errors", errors)
                    else:
                        # Non-dict output, assume passed
                        validation_passed = True
                        break
                else:
                    # Validator failed to run
                    context = context.with_artifact(
                        "validation_errors", [validate_result.error]
                    )

                # Step 5: Debug and fix (if validation failed)
                if not validation_passed and iteration < self.max_iterations:
                    step5 = self._add_step(
                        result, f"debug_fix_iter{iteration}", "DebugEngineer"
                    )
                    self.log.info("step_5_fix", iteration=iteration)

                    debug_result = await self.debug_engineer.execute(
                        f"Fix validation errors in YAML config: {context.artifacts.get('validation_errors')}",
                        context,
                    )
                    self._complete_step(step5, debug_result)

                    if debug_result.success and isinstance(debug_result.output, dict):
                        fixes = debug_result.output.get("fixes", [])
                        if fixes:
                            # Try to regenerate with fixes
                            context = context.with_artifact("fixes", fixes)
                            regen_result = await self.config_generator.execute(
                                "Apply fixes and regenerate YAML",
                                context,
                            )
                            if regen_result.success:
                                yaml_config = regen_result.artifacts.get(
                                    "yaml_config", yaml_config
                                )
                                context = context.with_artifact("yaml_config", yaml_config)

            if not validation_passed:
                return self._finalize_result(
                    result,
                    False,
                    f"Validation failed after {iteration} iterations",
                )

            # Step 6: Update ADO ticket
            if ticket_id:
                step6 = self._add_step(result, "update_ticket", "ADOIntegrator")
                self.log.info("step_6_update_ticket")

                ado_result = await self.ado_integrator.update_progress(
                    ticket_id=int(ticket_id),
                    status="Resolved",
                    completed_tasks=[
                        "Parsed mapping file",
                        "Generated YAML configuration",
                        "Validated configuration",
                    ],
                    in_progress_tasks=["PR review pending"],
                    artifacts=[output_path or "generated yaml"],
                    context=context,
                )
                self._complete_step(step6, ado_result)

            # Save YAML if output path provided
            if output_path:
                from ..tools.file_tools import write_file

                write_file(output_path, yaml_config)
                result.artifacts["output_path"] = output_path

            return self._finalize_result(result, True)

        except Exception as e:
            self.log.error("workflow_error", error=str(e), exc_info=True)
            return self._finalize_result(result, False, str(e))
