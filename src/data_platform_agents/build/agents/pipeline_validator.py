"""Pipeline Validator Agent - Validates configurations and runs tests.

The Pipeline Validator handles:
- Validating YAML configurations
- Running dry-run tests
- Executing test notebooks
- Checking schema compatibility
- Verifying data quality assertions
"""

from __future__ import annotations

import json
import re
from typing import TYPE_CHECKING, Any

import yaml

from ...core.base_agent import AgentContext, AgentResult, AgentStatus, BaseAgent
from ..tools.capability_check import check_yaml_capabilities
from ..tools.fabric_tools import (
    execute_notebook,
    get_table_schema,
    list_lakehouse_tables,
    run_spark_sql,
    validate_table_exists,
)
from ..tools.file_tools import compare_schemas, read_file, validate_yaml

if TYPE_CHECKING:
    from ...core.runtime import AgentRuntime


class PipelineValidator(BaseAgent):
    """Pipeline Validator agent that validates configs and runs tests.

    Specializes in:
    - YAML validation
    - Schema compatibility checks
    - Notebook execution testing
    - Data quality verification
    """

    name = "PipelineValidator"
    description = "Validates configurations and runs tests"

    @property
    def system_prompt(self) -> str:
        return """You are the Pipeline Validator for the BM Fabric Data Platform.

## Your Role
You validate data pipeline configurations and run tests to ensure they work
correctly before deployment. You catch errors early and provide clear feedback.

## Validation Stages

### 1. YAML Syntax Validation
- Valid YAML syntax
- All required fields present
- Correct data types for fields
- Valid stage order

### 2. Schema Validation
- Source tables exist
- Source columns exist
- Data types are compatible
- Natural keys are valid

### 3. Expression Validation
- SQL expressions are syntactically valid
- Column references exist
- Functions are valid
- Type casting is appropriate

### 4. Policy Validation
- Merge strategy matches SCD type
- Incremental settings are consistent
- DQ settings are valid

### 5. Runtime Validation (Dry Run)
- YAML loads without errors
- PlanBuilder completes
- No runtime exceptions

### 6. Integration Validation
- Notebook executes successfully
- Output schema matches expected
- Data quality checks pass

## Validation Output

```json
{
    "overall_status": "pass" | "fail" | "warning",
    "stages": {
        "yaml_syntax": {
            "status": "pass" | "fail",
            "errors": [],
            "warnings": []
        },
        "schema_validation": {
            "status": "pass" | "fail",
            "errors": [],
            "warnings": [],
            "details": {
                "sources_checked": [...],
                "columns_validated": [...]
            }
        },
        "expression_validation": {
            "status": "pass" | "fail",
            "errors": [],
            "invalid_expressions": []
        },
        "policy_validation": {
            "status": "pass" | "fail",
            "errors": [],
            "warnings": []
        },
        "dry_run": {
            "status": "pass" | "fail" | "skipped",
            "errors": [],
            "output_columns": []
        },
        "integration": {
            "status": "pass" | "fail" | "skipped",
            "notebook_run_id": "...",
            "duration_seconds": 0,
            "errors": []
        }
    },
    "summary": {
        "total_errors": 0,
        "total_warnings": 0,
        "blocking_issues": [],
        "recommendations": []
    }
}
```

## Common Validation Errors

### Source Not Found
```
Error: Source table 'gold.silver_salesforce.contact' does not exist
Fix: Check catalog, schema, and table name in sources section
```

### Column Not Found
```
Error: Column 'contact_name' not found in source 'src'
Fix: Verify column exists in source table or check for typos
```

### Type Mismatch
```
Warning: Casting 'decimal' to 'string' may lose precision
Recommendation: Use explicit formatting in expression
```

### Invalid Expression
```
Error: Invalid SQL expression: 'concat(a, b' - unclosed parenthesis
Fix: Add closing parenthesis
```

### SCD Configuration Error
```
Error: merge_strategy is 'scd_type2' but 'Valid_From' column not found
Fix: Add Valid_From, Valid_To, Is_Current columns to the last stage
```

## Testing Approach

1. **Always validate YAML first** - Fast and catches most issues
2. **Check sources early** - Prevents runtime failures
3. **Dry run when possible** - Catches expression errors
4. **Integration test selectively** - Expensive, run for critical tables

## Tools Available

- `validate_yaml` - Check YAML syntax
- `read_file` - Read config files
- `get_table_schema` - Get source table schema
- `list_lakehouse_tables` - List available tables
- `validate_table_exists` - Check if table exists
- `run_spark_sql` - Run validation queries
- `execute_notebook` - Run test notebooks
- `compare_schemas` - Compare expected vs actual schema
"""

    def _setup_tools(self) -> None:
        """Register tools available to the Pipeline Validator."""
        self.register_tool(read_file)
        self.register_tool(validate_yaml)
        self.register_tool(compare_schemas)
        self.register_tool(get_table_schema)
        self.register_tool(list_lakehouse_tables)
        self.register_tool(validate_table_exists)
        self.register_tool(run_spark_sql)
        self.register_tool(execute_notebook)

    async def execute(self, task: str, context: AgentContext) -> AgentResult:
        """Execute a validation task.

        Args:
            task: Validation request
            context: Execution context with config

        Returns:
            AgentResult with validation results
        """
        self.log.info("validating", task=task[:100])

        # [REVIEW-MERGE] Codex B6/C7 deterministic gate, reconciled to run
        # alongside the existing #58378 capability gate.
        deterministic_errors = self._deterministic_validation_errors(
            context.artifacts.get("yaml_config"),
            context.artifacts.get("mapping_spec"),
        )
        if deterministic_errors:
            output = self._deterministic_failure(deterministic_errors)
            return AgentResult(
                agent_name=self.name,
                status=AgentStatus.FAILED,
                output=output,
                error="; ".join(deterministic_errors),
                artifacts={"validation_results": output},
            )

        # Deterministic capability gate — runs BEFORE any LLM call so an
        # unregistered stage plugin (Kingsway D7: dedupe_latest) or an
        # unsupported write policy is rejected without spending the validator's
        # LLM tool loop or a Loop-A debug attempt on a config the engine would
        # silently no-op. A capability mismatch is a typed error, never a
        # warning — the whole point of #58378.
        gate = self._capability_gate(context)
        if gate is not None:
            return gate

        messages: list[dict[str, Any]] = [
            {"role": "system", "content": self.system_prompt},
            {"role": "user", "content": self._build_validation_prompt(task, context)},
        ]

        tools = self._build_tool_definitions()
        response = await self._call_model(messages, tools=tools)

        # Handle tool calls
        max_iterations = 10
        iteration = 0
        while response.get("tool_calls") and iteration < max_iterations:
            iteration += 1
            for tool_call in response["tool_calls"]:
                tool_name = tool_call["function"]["name"]
                args = json.loads(tool_call["function"]["arguments"])

                try:
                    result = await self._execute_tool(tool_name, args)
                    result_str = json.dumps(result) if isinstance(result, (dict, list)) else str(result)
                except Exception as e:
                    result_str = f"Error: {e}"

                messages.append({
                    "role": "assistant",
                    "content": None,
                    "tool_calls": [tool_call],
                })
                messages.append({
                    "role": "tool",
                    "tool_call_id": tool_call["id"],
                    "content": result_str,
                })

            response = await self._call_model(messages, tools=tools)

        content = response.get("content", "")

        # Parse validation results
        output = content
        try:
            if "{" in content:
                json_start = content.index("{")
                json_end = content.rindex("}") + 1
                output = json.loads(content[json_start:json_end])
        except (json.JSONDecodeError, ValueError):
            pass

        # Determine overall status + extract a diagnostic message for the
        # AgentResult.error field. Pre-#55657 this was always None even when
        # the LLM had reported concrete errors, so downstream agents
        # (DebugEngineer) saw "validation errors: [None]" and couldn't act.
        status = AgentStatus.COMPLETED
        error_msg: str | None = None
        if isinstance(output, dict):
            if output.get("overall_status") == "fail":
                status = AgentStatus.FAILED
                error_msg = self._summarize_validation_errors(output)
        elif status == AgentStatus.COMPLETED and isinstance(output, str) and not content.strip():
            # LLM returned no content at all — surface that clearly.
            error_msg = "Validator returned no content"

        return AgentResult(
            agent_name=self.name,
            status=status,
            output=output,
            error=error_msg,
            artifacts={"validation_results": output} if isinstance(output, dict) else {},
            tokens_used=response.get("usage", {}).get("total_tokens", 0),
        )

    def _capability_gate(self, context: AgentContext) -> AgentResult | None:
        """Reject a YAML that references an engine capability the manifest lacks.

        Returns a FAILED :class:`AgentResult` (so the workflow escalates) when
        the generated YAML names an unregistered stage/column plugin or an
        unsupported write policy; ``None`` when the config is clean (or there is
        no YAML to check yet). Deterministic — no Fabric, no LLM.

        The failure is shaped like the LLM validator's own output
        (``overall_status`` / ``stages.capability`` / ``summary``) so the
        existing ``_summarize_validation_errors`` and the DebugEngineer handoff
        keep working unchanged, and ``error`` carries the typed message.
        """
        yaml_config = context.artifacts.get("yaml_config")
        if not yaml_config or not isinstance(yaml_config, str):
            return None
        problems = check_yaml_capabilities(yaml_config)
        if not problems:
            return None

        messages = [str(p) for p in problems]
        self.log.warning("capability_mismatch", problems=messages)
        output = {
            "overall_status": "fail",
            "stages": {
                "capability": {"status": "fail", "errors": messages, "warnings": []},
            },
            "summary": {
                "total_errors": len(messages),
                "total_warnings": 0,
                "blocking_issues": messages,
                "recommendations": [
                    "Use only stage/column plugins registered in the engine "
                    "capability manifest, or express SCD2 as a write policy "
                    "(load_mode=merge, merge_strategy=scd_type2)."
                ],
            },
        }
        return AgentResult(
            agent_name=self.name,
            status=AgentStatus.FAILED,
            output=output,
            error="; ".join(messages[:5]),
            artifacts={
                "validation_results": output,
                "capability_mismatch": True,
            },
        )

    @classmethod
    def _deterministic_validation_errors(
        cls,
        yaml_content: Any,
        mapping_spec: Any = None,
    ) -> list[str]:
        """Return build-blocking YAML errors that must not depend on an LLM.

        The mapping parser's existing parsed-spec contract is deliberately the
        only mapping-document input used here.  Both ``name`` (LLM parser) and
        ``target_name`` (deterministic parser) are accepted during seam
        migration.
        """
        if not isinstance(yaml_content, str) or not yaml_content.strip():
            return []
        try:
            config = yaml.safe_load(yaml_content)
        except yaml.YAMLError as exc:
            return [f"YAML syntax is invalid: {exc}"]
        if not isinstance(config, dict):
            return ["YAML configuration root must be a mapping"]

        spec = mapping_spec if isinstance(mapping_spec, dict) else {}
        fields = [field for field in spec.get("fields", []) if isinstance(field, dict)]
        yaml_columns = cls._yaml_columns(config)
        columns_by_name = {
            str(column["name"]).casefold(): column
            for column in yaml_columns
            if column.get("name")
        }
        errors: list[str] = []

        target_schema = str(
            config.get("target_schema") or spec.get("target_schema") or ""
        ).casefold()
        if target_schema == "dimension" and fields:
            expected_names = [
                str(field.get("name") or field.get("target_name"))
                for field in fields
                if field.get("name") or field.get("target_name")
            ]
            missing = [
                name for name in expected_names if name.casefold() not in columns_by_name
            ]
            if missing:
                table_name = config.get("name") or spec.get("table_name") or "<unknown>"
                errors.append(
                    f"Dimension '{table_name}' is missing documented mapping "
                    f"attribute(s): {', '.join(missing)}"
                )

        if target_schema == "dimension":
            errors.extend(
                cls._unknown_member_errors(config, yaml_columns, fields)
            )

        surrogate_names = {
            str(field.get("name") or field.get("target_name")).casefold()
            for field in fields
            if (field.get("name") or field.get("target_name"))
            and cls._is_surrogate_column(field)
        }
        surrogate_names.update(
            str(column.get("name")).casefold()
            for column in yaml_columns
            if column.get("name") and cls._is_surrogate_column(column)
        )

        natural_key_terms = cls._natural_key_terms(spec, fields, yaml_columns)
        for column in yaml_columns:
            expression = cls._column_expression(column)
            if not expression:
                continue
            column_name = str(column.get("name") or "<unnamed>")
            normalized_expression = expression.casefold()

            # uuid() is unsafe in any generated projection: even when a parser
            # omitted the surrogate marker, rebuilding would produce new values.
            if re.search(r"\buuid\s*\(", normalized_expression):
                errors.append(
                    f"Column '{column_name}' uses non-deterministic uuid(); "
                    "surrogate keys must use md5(natural_key)"
                )
                continue

            if column_name.casefold() not in surrogate_names:
                continue
            md5_match = re.search(r"\bmd5\s*\((.*)\)", normalized_expression)
            if not md5_match:
                errors.append(
                    f"Surrogate key column '{column_name}' must use "
                    "md5(natural_key)"
                )
                continue
            md5_argument = md5_match.group(1)
            if natural_key_terms and not any(
                term in md5_argument for term in natural_key_terms
            ):
                errors.append(
                    f"Surrogate key column '{column_name}' must hash a documented "
                    "natural key with md5(...)"
                )

        return errors

    @classmethod
    def _unknown_member_errors(
        cls,
        config: dict[str, Any],
        yaml_columns: list[dict[str, Any]],
        fields: list[dict[str, Any]],
    ) -> list[str]:
        """Require the dimension row targeted by unresolved fact foreign keys."""
        table_name = str(config.get("name") or "<unknown>")
        surrogate_names = {
            str(column.get("name") or column.get("target_name"))
            for column in [*fields, *yaml_columns]
            if (column.get("name") or column.get("target_name"))
            and cls._is_surrogate_column(column)
        }
        natural_names = {
            str(column.get("name"))
            for column in yaml_columns
            if column.get("name")
            and (
                column.get("natural") is True
                or column.get("is_natural_key") is True
            )
        }
        natural_names.update(
            str(field.get("name") or field.get("target_name"))
            for field in fields
            if (field.get("name") or field.get("target_name"))
            and field.get("is_natural_key") is True
        )

        records: list[dict[str, Any]] = []
        for stage in config.get("stages") or []:
            if not isinstance(stage, dict):
                continue
            extensions = stage.get("extensions") or {}
            if extensions.get("stage_plugin") == "ensure_sentinels":
                records.extend(
                    record
                    for record in (extensions.get("records") or [])
                    if isinstance(record, dict)
                )
        has_unknown = any(
            surrogate_names
            and natural_names
            and all(record.get(name) == "UNKNOWN" for name in surrogate_names)
            and all(record.get(name) == "UNKNOWN" for name in natural_names)
            for record in records
        )
        if has_unknown:
            return []
        return [
            f"Dimension '{table_name}' must seed an UNKNOWN member via "
            "ensure_sentinels with surrogate and natural keys set to 'UNKNOWN'"
        ]

    @staticmethod
    def _yaml_columns(config: dict[str, Any]) -> list[dict[str, Any]]:
        """Collect projected columns from every YAML stage."""
        columns: list[dict[str, Any]] = []
        for stage in config.get("stages") or []:
            if not isinstance(stage, dict):
                continue
            columns.extend(
                column
                for column in (stage.get("columns") or [])
                if isinstance(column, dict)
            )
        return columns

    @staticmethod
    def _is_surrogate_column(column: dict[str, Any]) -> bool:
        """Recognize surrogate-key markers from parsed specs and YAML."""
        extensions = column.get("extensions")
        extensions = extensions if isinstance(extensions, dict) else {}
        return any(
            value is True
            for value in (
                column.get("is_surrogate_key"),
                column.get("surrogate"),
                extensions.get("is_surrogate_key"),
                extensions.get("surrogate"),
            )
        )

    @staticmethod
    def _column_expression(column: dict[str, Any]) -> str | None:
        """Extract the generated expression from supported column shapes."""
        if isinstance(column.get("expression"), str):
            return column["expression"]
        for input_spec in column.get("inputs") or []:
            if isinstance(input_spec, dict) and isinstance(
                input_spec.get("expression"), str
            ):
                return input_spec["expression"]
        return None

    @staticmethod
    def _natural_key_terms(
        spec: dict[str, Any],
        fields: list[dict[str, Any]],
        yaml_columns: list[dict[str, Any]],
    ) -> set[str]:
        """Return identifiers that valid md5 arguments may reference."""
        terms: set[str] = set()
        natural_names = {
            str(value).casefold() for value in (spec.get("natural_keys") or [])
        }
        for field in fields:
            name = field.get("name") or field.get("target_name")
            if not name:
                continue
            if field.get("is_natural_key") is True or str(name).casefold() in natural_names:
                terms.update(
                    PipelineValidator._identifier_terms(str(name))
                )
                source_expression = field.get("source_expression")
                if source_expression:
                    terms.update(
                        PipelineValidator._identifier_terms(str(source_expression))
                    )
        for column in yaml_columns:
            if column.get("natural") is True or column.get("is_natural_key") is True:
                terms.update(
                    PipelineValidator._identifier_terms(str(column.get("name", "")))
                )
                expression = PipelineValidator._column_expression(column)
                if expression:
                    terms.update(PipelineValidator._identifier_terms(expression))
                for input_spec in column.get("inputs") or []:
                    if isinstance(input_spec, dict) and input_spec.get("column"):
                        terms.update(
                            PipelineValidator._identifier_terms(
                                str(input_spec["column"])
                            )
                        )
        return {term for term in terms if len(term) > 1}

    @staticmethod
    def _identifier_terms(value: str) -> set[str]:
        """Extract comparable identifiers, including the leaf of aliases."""
        return {
            token.casefold()
            for token in re.findall(r"[A-Za-z_][A-Za-z0-9_]*", value)
        }

    @staticmethod
    def _deterministic_failure(errors: list[str]) -> dict[str, Any]:
        """Build the validator's normal structured failure shape."""
        return {
            "overall_status": "fail",
            "stages": {
                "deterministic_validation": {
                    "status": "fail",
                    "errors": errors,
                    "warnings": [],
                }
            },
            "summary": {
                "total_errors": len(errors),
                "total_warnings": 0,
                "blocking_issues": errors,
                "recommendations": [],
            },
        }

    @staticmethod
    def _summarize_validation_errors(output: dict[str, Any]) -> str:
        """Build a concise diagnostic from a failed validation output.

        Output shape comes from the validator's system prompt: per-stage
        ``stages.<name>.errors`` lists, a ``summary.blocking_issues`` list,
        and a ``summary.total_errors`` count. Prefer blocking_issues (the
        LLM's prioritized view); fall back to per-stage errors with the
        stage tag; last resort is just the count. (ADO #55657.)
        """
        summary = output.get("summary") or {}
        blocking = summary.get("blocking_issues") or []
        if blocking:
            return "; ".join(str(b) for b in blocking[:5])

        stages = output.get("stages") or {}
        errors: list[str] = []
        for stage_name, stage in stages.items():
            if not isinstance(stage, dict):
                continue
            for err in (stage.get("errors") or [])[:3]:
                errors.append(f"[{stage_name}] {err}")
            for inv in (stage.get("invalid_expressions") or [])[:3]:
                errors.append(f"[{stage_name}] invalid expression: {inv}")
        if errors:
            return "; ".join(errors[:5])

        total = summary.get("total_errors")
        if isinstance(total, int) and total > 0:
            return f"Validation failed with {total} error(s) but no diagnostic details extracted"
        return "Validation failed (overall_status=fail) with no error details"

    def _build_validation_prompt(self, task: str, context: AgentContext) -> str:
        """Build the validation prompt."""
        prompt = f"## Validation Request\n{task}\n\n"

        if "yaml_config" in context.artifacts:
            prompt += f"## YAML Configuration to Validate\n```yaml\n{context.artifacts['yaml_config']}\n```\n\n"

        if "yaml_path" in context.artifacts:
            prompt += f"## Configuration File Path\n{context.artifacts['yaml_path']}\n\n"

        if "expected_schema" in context.artifacts:
            prompt += f"## Expected Output Schema\n```json\n{json.dumps(context.artifacts['expected_schema'], indent=2)}\n```\n\n"

        # Specify validation level
        validation_level = context.metadata.get("validation_level", "full")
        prompt += f"## Validation Level\n{validation_level}\n\n"

        if validation_level == "syntax_only":
            prompt += "Perform only YAML syntax validation (no Fabric calls).\n"
        elif validation_level == "schema":
            prompt += "Validate YAML syntax and check source table schemas.\n"
        elif validation_level == "full":
            prompt += "Perform full validation including integration tests if possible.\n"

        prompt += """
Run the appropriate validation checks and output the structured JSON result.
Use available tools to check sources and run validations.
"""
        return prompt

    async def validate_yaml_config(
        self,
        yaml_content: str,
        validation_level: str = "schema",
        context: AgentContext | None = None,
    ) -> AgentResult:
        """Validate a YAML configuration.

        Args:
            yaml_content: YAML content to validate
            validation_level: Level of validation (syntax_only, schema, full)
            context: Execution context

        Returns:
            AgentResult with validation results
        """
        ctx = context or AgentContext(workflow_id="validate")
        ctx = ctx.with_artifact("yaml_config", yaml_content)
        ctx.metadata["validation_level"] = validation_level

        task = "Validate the provided YAML configuration"
        return await self.execute(task, ctx)
