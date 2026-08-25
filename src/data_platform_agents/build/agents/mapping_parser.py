"""Mapping Parser Agent - Parses markdown mapping files into structured specs.

The Mapping Parser handles:
- Reading markdown mapping files from design/mapping/
- Extracting field definitions and transformations
- Identifying natural keys and data types
- Validating source table references
- Outputting structured specifications for YAML generation
"""

from __future__ import annotations

import json
from typing import TYPE_CHECKING, Any

from ...core.base_agent import AgentContext, AgentResult, AgentStatus, BaseAgent
from ..tools.file_tools import (
    list_files,
    parse_mapping_file,
    read_file,
)

if TYPE_CHECKING:
    from ...core.runtime import AgentRuntime


class MappingParser(BaseAgent):
    """Mapping Parser agent that extracts structured data from mapping files.

    Specializes in:
    - Markdown table parsing
    - Field mapping extraction
    - Transformation expression identification
    - Natural key detection
    """

    name = "MappingParser"
    description = "Parses mapping MD files into structured specifications"

    @property
    def system_prompt(self) -> str:
        return """You are the Mapping Parser for the BM Fabric Data Platform.

## Your Role
You parse markdown mapping specification files and extract structured data
that can be used to generate delta-gen YAML configurations.

## Input Format (Mapping Files)

Mapping files are markdown documents with:
1. Document header with table name and description
2. Load mode section (incremental/full)
3. Markdown table with field mappings

### Typical Table Headers
| Source System | Source Table | Source Fields | Target Field | Natural Key | Data Type | IsNull? | DefaultValue | Notes |

## Output Format

You must output a structured specification:
```json
{
    "table_name": "d_contact",
    "layer": "gold",
    "target_schema": "dimension",
    "description": "Contact dimension with SCD Type 2",
    "load_mode": "incremental",
    "watermark_column": "last_modified_date",
    "sources": [
        {
            "name": "src",
            "catalog": "gold",
            "schema": "silver_salesforce",
            "table": "contact"
        }
    ],
    "fields": [
        {
            "name": "ContactID",
            "data_type": "string",
            "nullable": false,
            "is_natural_key": false,
            "is_surrogate_key": true,
            "source_expression": "uuid()",
            "default": null,
            "description": "Surrogate key"
        },
        {
            "name": "ContactNaturalID",
            "data_type": "string",
            "nullable": false,
            "is_natural_key": true,
            "source_expression": "FCANumber",
            "description": "Natural key - FCA number"
        }
    ],
    "natural_keys": ["ContactNaturalID"],
    "scd_type": 2,
    "joins": [
        {
            "name": "account_join",
            "type": "left",
            "source": "account",
            "condition": "src.account_id = account.account_id"
        }
    ],
    "stages": ["transform", "dedupe", "scd_history"],
    "dq_rules": [
        {
            "column": "ContactNaturalID",
            "rule": "not_null",
            "action": "reject"
        }
    ]
}
```

## Field Mapping Rules

### Data Type Mapping
- STRING, VARCHAR, CHAR, TEXT → "string"
- INT, INTEGER, BIGINT → "integer" or "long"
- DECIMAL, DEC, NUMERIC → "decimal"
- FLOAT, DOUBLE, REAL → "double"
- BOOLEAN, BOOL → "boolean"
- DATE → "date"
- DATETIME, TIMESTAMP → "timestamp"

### Source Expression Patterns
- Simple column: `column_name` → `source.column_name`
- Cast: `cast(col as TYPE)` → keep as expression
- Function: `uuid()`, `concat()` → keep as expression
- Conditional: `CASE WHEN...` → keep as expression

### Identifying Special Fields
- Natural keys: Look for "Natural Key = Yes" or "natural" in column type
- Surrogate keys: Usually generated with `uuid()` or `guid()`
- SCD columns: `Valid_From`, `Valid_To`, `Is_Current`
- Audit columns: `CreatedDate`, `ModifiedDate`

## Common Patterns to Detect

### SCD Type 2 Indicators
- `Valid_From`, `Valid_To`, `Is_Current` columns
- Window functions with `LEAD()` or `LAG()`
- Partitioning by natural key

### Incremental Load Indicators
- Watermark column mention
- Filter on modified date
- "Incremental" in load mode

### Join Indicators
- Multiple source tables
- Foreign key references
- Lookup patterns

## Validation

Before outputting, validate:
1. All natural key columns are defined
2. Data types are valid
3. Source tables are referenced consistently
4. Required fields are not nullable without defaults
5. Expressions are syntactically valid

If you find issues, include them in an "errors" array in the output.
"""

    def _setup_tools(self) -> None:
        """Register tools available to the Mapping Parser."""
        self.register_tool(read_file)
        self.register_tool(list_files)
        self.register_tool(parse_mapping_file)

    async def execute(self, task: str, context: AgentContext) -> AgentResult:
        """Execute a mapping parsing task.

        Args:
            task: Request to parse a mapping file
            context: Execution context

        Returns:
            AgentResult with structured specification
        """
        self.log.info("parsing_mapping", task=task[:100])

        messages: list[dict[str, Any]] = [
            {"role": "system", "content": self.system_prompt},
            {"role": "user", "content": self._build_parse_prompt(task, context)},
        ]

        tools = self._build_tool_definitions()
        response = await self._call_model(messages, tools=tools)

        # Handle tool calls
        max_iterations = 5
        iteration = 0
        while response.get("tool_calls") and iteration < max_iterations:
            iteration += 1
            for tool_call in response["tool_calls"]:
                tool_name = tool_call["function"]["name"]
                args = json.loads(tool_call["function"]["arguments"])

                result = await self._execute_tool(tool_name, args)
                result_str = json.dumps(result) if isinstance(result, (dict, list)) else str(result)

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

        # Extract JSON output
        output = content
        try:
            if "{" in content:
                json_start = content.index("{")
                json_end = content.rindex("}") + 1
                output = json.loads(content[json_start:json_end])
        except (json.JSONDecodeError, ValueError):
            pass

        # Treat an explicitly-flagged "not found" output as a hard failure
        # rather than passing an empty spec downstream. ConfigGenerator was
        # receiving these and either producing garbage or tripping content
        # filters because the prompt looked degenerate.
        if isinstance(output, dict):
            if output.get("not_found") is True:
                return AgentResult(
                    agent_name=self.name,
                    status=AgentStatus.FAILED,
                    error=f"Mapping file not found. Parser reported: {output.get('errors', [])}",
                    output=output,
                )
            if not output.get("fields") and output.get("errors"):
                return AgentResult(
                    agent_name=self.name,
                    status=AgentStatus.FAILED,
                    error=f"Empty mapping spec with errors: {output.get('errors')}",
                    output=output,
                )

        return AgentResult(
            agent_name=self.name,
            status=AgentStatus.COMPLETED,
            output=output,
            artifacts={"mapping_spec": output} if isinstance(output, dict) else {},
            tokens_used=response.get("usage", {}).get("total_tokens", 0),
        )

    def _build_parse_prompt(self, task: str, context: AgentContext) -> str:
        """Build the parsing prompt."""
        prompt = f"## Request\n{task}\n\n"

        # If mapping file path is in context, include it
        if "mapping_file" in context.artifacts:
            prompt += f"## Mapping File Path\n{context.artifacts['mapping_file']}\n\n"

        if "mapping_content" in context.artifacts:
            prompt += f"## Mapping File Content\n```markdown\n{context.artifacts['mapping_content']}\n```\n\n"

        # If the workflow passed repo_path / table_name / layer, surface them
        # so the LLM knows where to look. Without this hint the parser was
        # blind to the repo root and silently produced an empty spec.
        repo_path = context.artifacts.get("repo_path")
        table_name = context.artifacts.get("table_name")
        layer = context.artifacts.get("layer")
        if repo_path and "mapping_content" not in context.artifacts:
            prompt += "## Where to look\n"
            prompt += f"Repository root: `{repo_path}`\n"
            if table_name:
                prompt += f"Target table: `{table_name}`\n"
            if layer:
                prompt += f"Layer: `{layer}`\n"
            prompt += (
                "Mapping markdown files live under "
                "`<repo>/<client-subdir>/design/mapping/<layer>/<schema>/<table>.md` "
                "(or `.MD`). Use `list_files` with a recursive glob to locate the file "
                "(e.g. `list_files(pattern='**/design/mapping/**/" + (table_name or "*") + ".*', root_path='" + repo_path + "')`), "
                "then read it with `read_file`.\n\n"
            )

        prompt += """
Please parse this mapping file and output a structured JSON specification.
Use the tools to read the file if needed.
Ensure the output can be used to generate a delta-gen YAML configuration.
If you cannot locate the mapping file, set the top-level field `not_found` to `true` and explain in `errors`.
"""
        return prompt

    async def parse_file(
        self,
        file_path: str,
        context: AgentContext | None = None,
    ) -> AgentResult:
        """Convenience method to parse a specific mapping file.

        Args:
            file_path: Path to the mapping MD file
            context: Execution context

        Returns:
            AgentResult with parsed specification
        """
        ctx = context or AgentContext(workflow_id="parse")

        # Read the file content
        try:
            content = read_file(file_path)
            ctx = ctx.with_artifact("mapping_file", file_path)
            ctx = ctx.with_artifact("mapping_content", content)
        except FileNotFoundError:
            return AgentResult(
                agent_name=self.name,
                status=AgentStatus.FAILED,
                error=f"File not found: {file_path}",
            )

        task = f"Parse the mapping file at {file_path} and extract the structured specification."
        return await self.execute(task, ctx)
