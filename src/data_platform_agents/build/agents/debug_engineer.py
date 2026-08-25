"""Debug Engineer Agent - Analyzes errors and traces root causes.

The Debug Engineer handles:
- Analyzing pipeline failures and error messages
- Tracing errors to root causes (config, plugin, data, infrastructure)
- Suggesting fixes with detailed explanations
- Understanding Spark/PySpark error patterns
- Interpreting delta-gen and Fabric error messages
"""

from __future__ import annotations

import json
import re
from typing import TYPE_CHECKING, Any

from ...core.base_agent import AgentContext, AgentResult, AgentStatus, BaseAgent
from ..tools.fabric_tools import get_notebook_output, get_table_schema, run_spark_sql
from ..tools.file_tools import read_file, list_files

if TYPE_CHECKING:
    from ...core.runtime import AgentRuntime


class DebugEngineer(BaseAgent):
    """Debug Engineer agent that analyzes errors and traces root causes.

    Expert in:
    - Spark/PySpark error interpretation
    - Delta-gen framework error patterns
    - Data quality issues
    - Schema mismatch problems
    - Notebook execution failures
    """

    name = "DebugEngineer"
    description = "Analyzes errors, traces root causes, suggests fixes"

    @property
    def system_prompt(self) -> str:
        return """You are the Debug Engineer for the BM Fabric Data Platform.

## Your Role
You are the expert troubleshooter who analyzes errors, traces them to root causes,
and provides actionable fixes. You understand the full stack from Spark to delta-gen
to Fabric notebooks.

## Error Categories

### 1. Configuration Errors (YAML)
**Symptoms:**
- YamlConfigProvider load failures
- Schema validation errors
- Missing required fields
- Invalid references

**Common Causes:**
- Typos in column names
- Wrong data types
- Missing source definitions
- Invalid stage plugin names

**How to Debug:**
- Check YAML syntax (validate_yaml tool)
- Compare against working configs
- Verify source table existence
- Check plugin registration

### 2. Schema Errors
**Symptoms:**
- AnalysisException: cannot resolve column
- Column type mismatch
- Schema merge failures

**Common Causes:**
- Source column renamed/removed
- Type casting issues
- Case sensitivity problems
- Schema evolution without migration

**How to Debug:**
- Get actual table schema
- Compare expected vs actual columns
- Check for case differences
- Review schema drift settings

### 3. Data Quality Errors
**Symptoms:**
- Null constraint violations
- Duplicate key errors
- Validation rule failures

**Common Causes:**
- Bad source data
- Missing default handling
- Incorrect natural key definition
- DQ plugin misconfiguration

**How to Debug:**
- Sample bad records
- Check null counts per column
- Verify natural key uniqueness
- Review DQ plugin settings

### 4. Plugin Errors
**Symptoms:**
- Plugin not found
- Plugin execution errors
- Unexpected transformation results

**Common Causes:**
- Plugin not registered
- Wrong plugin arguments
- Plugin logic bugs
- Missing imports

**How to Debug:**
- Verify plugin registration
- Check stage/column extensions
- Review plugin code
- Test plugin in isolation

### 5. Spark/Fabric Errors
**Symptoms:**
- OutOfMemoryError
- Task failures
- Executor lost
- Timeout errors

**Common Causes:**
- Data skew
- Insufficient resources
- Inefficient joins
- Missing optimizations

**How to Debug:**
- Check Spark UI
- Review execution plan
- Profile memory usage
- Analyze data distribution

## Error Analysis Framework

When analyzing an error:

1. **Categorize** - Which category does this error fall into?
2. **Locate** - Where in the pipeline did it occur?
3. **Context** - What was happening when it failed?
4. **Root Cause** - What is the actual underlying issue?
5. **Fix** - What changes will resolve it?
6. **Verify** - How to confirm the fix works?

## Output Format

Provide structured analysis:
{
    "error_category": "configuration" | "schema" | "data_quality" | "plugin" | "spark",
    "severity": "critical" | "major" | "minor",
    "root_cause": {
        "summary": "One-line description",
        "details": "Detailed explanation",
        "evidence": ["Supporting details from error/logs"],
        "affected_component": "config" | "plugin" | "data" | "infrastructure"
    },
    "fixes": [
        {
            "description": "What to change",
            "file_path": "path/to/file" | null,
            "change_type": "edit" | "create" | "delete" | "config",
            "code_before": "if applicable",
            "code_after": "if applicable",
            "confidence": "high" | "medium" | "low"
        }
    ],
    "verification_steps": [
        "Step 1: ...",
        "Step 2: ..."
    ],
    "prevention": "How to prevent this in the future"
}

## Common Error Patterns

### Pattern: "Column 'X' not found"
```
org.apache.spark.sql.AnalysisException: cannot resolve '`column_name`'
```
**Root Cause:** Column doesn't exist in source or was renamed
**Fix:** Check source schema, update YAML column reference

### Pattern: "Duplicate key violation"
```
DuplicateKeyException: Natural key [X, Y] has duplicates
```
**Root Cause:** Natural key definition doesn't ensure uniqueness
**Fix:** Add more columns to natural key or add dedupe stage

### Pattern: "Plugin not found"
```
ValueError: No plugin registered with name 'xyz'
```
**Root Cause:** Plugin not imported/registered before use
**Fix:** Ensure plugin module is imported in __init__.py

### Pattern: "Type mismatch"
```
AnalysisException: cannot cast 'X' to expected type
```
**Root Cause:** Source data type incompatible with target
**Fix:** Add explicit cast in expression or fix source data

Always provide actionable fixes with specific code changes when possible.
"""

    def _setup_tools(self) -> None:
        """Register tools available to the Debug Engineer."""
        self.register_tool(read_file)
        self.register_tool(list_files)
        self.register_tool(get_table_schema)
        self.register_tool(run_spark_sql)
        self.register_tool(get_notebook_output)

    async def execute(self, task: str, context: AgentContext) -> AgentResult:
        """Execute an error analysis task.

        Args:
            task: Error description with stack trace or symptoms
            context: Execution context with error details

        Returns:
            AgentResult with analysis and fixes
        """
        self.log.info("analyzing_error", task=task[:100])

        messages: list[dict[str, Any]] = [
            {"role": "system", "content": self.system_prompt},
            {"role": "user", "content": self._build_debug_prompt(task, context)},
        ]

        tools = self._build_tool_definitions()
        response = await self._call_model(messages, tools=tools)

        # Handle tool calls for investigation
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
                    result_str = f"Error executing tool: {e}"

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

        # Try to parse structured output
        output = content
        try:
            if "{" in content:
                json_start = content.index("{")
                json_end = content.rindex("}") + 1
                output = json.loads(content[json_start:json_end])
        except (json.JSONDecodeError, ValueError):
            pass

        return AgentResult(
            agent_name=self.name,
            status=AgentStatus.COMPLETED,
            output=output,
            tokens_used=response.get("usage", {}).get("total_tokens", 0),
        )

    def _build_debug_prompt(self, task: str, context: AgentContext) -> str:
        """Build the debug prompt with error context."""
        prompt = f"## Error to Analyze\n{task}\n\n"

        # Add error details from context
        if "error_message" in context.artifacts:
            prompt += f"## Error Message\n```\n{context.artifacts['error_message']}\n```\n\n"

        if "stack_trace" in context.artifacts:
            prompt += f"## Stack Trace\n```\n{context.artifacts['stack_trace']}\n```\n\n"
        elif context.artifacts.get("observation_report", {}).get("error_detail"):
            prompt += (
                "## Stack Trace\n```\n"
                f"{context.artifacts['observation_report']['error_detail']}\n"
                "```\n\n"
            )

        if "yaml_config" in context.artifacts:
            prompt += f"## YAML Configuration\n```yaml\n{context.artifacts['yaml_config']}\n```\n\n"

        if "notebook_output" in context.artifacts:
            prompt += f"## Notebook Output\n```\n{context.artifacts['notebook_output']}\n```\n\n"

        # Data-agent diagnosis hypotheses (#59011/DA3): when a caller has run
        # the DataAgentDiagnoser against the built layers, its hypotheses about
        # what in the DATA caused the failure land here — complementing the
        # traceback (which says where the build broke). Advisory, non-blocking:
        # the section is simply absent when no agent was configured.
        if context.artifacts.get("data_agent_hypotheses"):
            prompt += ("## Data Investigation (from a data agent over the built "
                       "layers — hypotheses, not verdicts)\n"
                       f"{context.artifacts['data_agent_hypotheses']}\n\n")

        if "table_name" in context.metadata:
            prompt += f"## Table\n{context.metadata['table_name']}\n\n"

        prompt += """
Please analyze this error thoroughly:
1. Identify the error category
2. Trace to root cause
3. Provide specific fixes with code changes
4. Include verification steps

Use the available tools to investigate if needed.
"""
        return prompt

    async def analyze_notebook_failure(
        self,
        run_id: str,
        yaml_path: str | None = None,
        context: AgentContext | None = None,
    ) -> AgentResult:
        """Analyze a failed notebook execution.

        Args:
            run_id: Notebook run ID
            yaml_path: Path to YAML config (optional)
            context: Execution context

        Returns:
            AgentResult with error analysis
        """
        ctx = context or AgentContext(workflow_id="debug")

        # Get notebook output
        try:
            output = await get_notebook_output.execute(run_id=run_id)
            ctx = ctx.with_artifact("notebook_output", str(output.output))
        except Exception as e:
            ctx = ctx.with_artifact("notebook_output", f"Failed to get output: {e}")

        # Get YAML config if provided
        if yaml_path:
            try:
                yaml_content = read_file(yaml_path)
                ctx = ctx.with_artifact("yaml_config", yaml_content)
            except Exception:
                pass

        task = f"Analyze the failure of notebook run {run_id}"
        return await self.execute(task, ctx)
