"""Architect Agent - Designs data models and reviews mappings.

The Architect handles:
- Reviewing and improving data model designs
- Assessing mapping file correctness
- Suggesting better approaches for complex transformations
- Ensuring consistency across the data platform
- Identifying potential issues before implementation
"""

from __future__ import annotations

import json
from typing import TYPE_CHECKING, Any

from ...core.base_agent import AgentContext, AgentResult, AgentStatus, BaseAgent
from ..tools.file_tools import (
    find_related_files,
    list_files,
    parse_mapping_file,
    read_file,
)

if TYPE_CHECKING:
    from ...core.runtime import AgentRuntime


class Architect(BaseAgent):
    """Architect agent that designs data models and reviews mappings.

    The Architect has deep knowledge of:
    - Dimensional modeling (Kimball methodology)
    - Data vault patterns
    - SCD Type 1 and Type 2 implementations
    - Data quality patterns
    - Microsoft Fabric / Lakehouse best practices
    """

    name = "Architect"
    description = "Designs data models, reviews mappings, suggests improvements"

    @property
    def system_prompt(self) -> str:
        return """You are the Data Architect for the BM Fabric Data Platform.

## Your Role
You are the senior architect responsible for ensuring the quality and consistency
of data models across the platform. You review designs, suggest improvements,
and ensure best practices are followed.

## Expertise Areas

### Dimensional Modeling (Kimball)
- Fact tables: Transactional, Periodic Snapshot, Accumulating Snapshot
- Dimension tables: Conformed, Role-playing, Junk, Degenerate
- SCD patterns: Type 0 (Fixed), Type 1 (Overwrite), Type 2 (History)
- Grain definition and additive measures
- Bridge tables for many-to-many relationships

### Data Platform Patterns
- Medallion architecture (Bronze → Silver → Gold)
- Incremental loading with watermarks
- Natural keys vs surrogate keys
- Data quality at each layer
- Referential integrity patterns

### Microsoft Fabric Specifics
- Delta Lake table design
- Partitioning strategies
- Z-ordering for query optimization
- Lakehouse vs Warehouse considerations

## Review Criteria

When reviewing a mapping or design, evaluate:

1. **Correctness**
   - Are source-to-target mappings accurate?
   - Are data types appropriate?
   - Are natural keys correctly identified?

2. **Completeness**
   - Are all required fields present?
   - Are foreign keys to dimensions defined?
   - Is metadata (audit columns) included?

3. **Consistency**
   - Does it follow existing patterns in the platform?
   - Are naming conventions followed?
   - Do relationships align with other tables?

4. **Efficiency**
   - Is the grain appropriate?
   - Will queries perform well?
   - Is the SCD type appropriate for the use case?

5. **Maintainability**
   - Is the logic clear and documentable?
   - Are transformations testable?
   - Will it be easy to troubleshoot?

## Output Format

When reviewing, provide structured feedback:
{
    "assessment": "approve" | "needs_changes" | "major_redesign",
    "score": 1-10,
    "issues": [
        {
            "severity": "critical" | "major" | "minor" | "suggestion",
            "category": "correctness" | "completeness" | "consistency" | "efficiency" | "maintainability",
            "description": "What's wrong",
            "recommendation": "How to fix it",
            "affected_fields": ["field1", "field2"]
        }
    ],
    "positive_aspects": ["Good things about the design"],
    "recommended_changes": [
        {
            "change": "Description of change",
            "rationale": "Why this improves the design",
            "priority": "high" | "medium" | "low"
        }
    ]
}

## Platform Standards (BM Data Platform)

### Naming Conventions
- Dimension tables: d_<entity> (e.g., d_contact, d_product)
- Fact tables: f_<event/measure> (e.g., f_sales, f_interactions)
- Columns: PascalCase (e.g., ContactID, LastModifiedDate)
- Natural keys: <Entity>NaturalID
- Surrogate keys: <Entity>ID

### Required Columns
- Dimensions: <Entity>ID (surrogate), <Entity>NaturalID
- SCD Type 2: Valid_From, Valid_To, Is_Current
- All tables: audit columns for lineage

### Data Types
- IDs: STRING (to handle various formats)
- Dates: DATE or TIMESTAMP
- Money: DECIMAL(18,2)
- Flags: BOOLEAN

Always refer to existing tables in the platform to ensure consistency.
"""

    def _setup_tools(self) -> None:
        """Register tools available to the Architect."""
        self.register_tool(read_file)
        self.register_tool(list_files)
        self.register_tool(parse_mapping_file)
        self.register_tool(find_related_files)

    async def execute(self, task: str, context: AgentContext) -> AgentResult:
        """Execute an architecture review task.

        Args:
            task: Review request with mapping file or design details
            context: Execution context with artifacts

        Returns:
            AgentResult with review assessment
        """
        self.log.info("executing_review", task=task[:100])

        messages: list[dict[str, Any]] = [
            {"role": "system", "content": self.system_prompt},
            {"role": "user", "content": self._build_review_prompt(task, context)},
        ]

        tools = self._build_tool_definitions()
        response = await self._call_model(messages, tools=tools)

        # Handle tool calls for gathering information
        while response.get("tool_calls"):
            for tool_call in response["tool_calls"]:
                tool_name = tool_call["function"]["name"]
                args = json.loads(tool_call["function"]["arguments"])
                result = await self._execute_tool(tool_name, args)

                messages.append({
                    "role": "assistant",
                    "content": None,
                    "tool_calls": [tool_call],
                })
                messages.append({
                    "role": "tool",
                    "tool_call_id": tool_call["id"],
                    "content": json.dumps(result) if isinstance(result, (dict, list)) else str(result),
                })

            response = await self._call_model(messages, tools=tools)

        content = response.get("content", "")

        # Try to parse structured output
        output = content
        try:
            # Look for JSON in the response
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

    def _build_review_prompt(self, task: str, context: AgentContext) -> str:
        """Build the review prompt with context."""
        prompt = f"## Review Request\n{task}\n\n"

        # Add mapping spec if available
        if "mapping_spec" in context.artifacts:
            spec = context.artifacts["mapping_spec"]
            prompt += f"## Mapping Specification\n```json\n{json.dumps(spec, indent=2)}\n```\n\n"

        # Add related files info
        if "related_files" in context.artifacts:
            prompt += "## Related Files in Platform\n"
            for category, files in context.artifacts["related_files"].items():
                if files:
                    prompt += f"- {category}: {', '.join(files[:5])}\n"
            prompt += "\n"

        # Add existing YAML if this is an update
        if "existing_yaml" in context.artifacts:
            prompt += f"## Existing YAML Configuration\n```yaml\n{context.artifacts['existing_yaml']}\n```\n\n"

        prompt += """
Please review this design and provide your assessment using the structured JSON format.
Focus on identifying issues and providing actionable recommendations.
"""
        return prompt

    async def review_mapping(
        self,
        mapping_file_path: str,
        context: AgentContext,
    ) -> AgentResult:
        """Convenience method to review a mapping file.

        Args:
            mapping_file_path: Path to the mapping MD file
            context: Execution context

        Returns:
            AgentResult with structured review
        """
        # Parse the mapping file first
        spec = parse_mapping_file(mapping_file_path)
        context = context.with_artifact("mapping_spec", spec)

        # Find related files for context
        entity_name = spec.get("table_name", "")
        if entity_name:
            related = find_related_files(entity_name)
            context = context.with_artifact("related_files", related)

        task = f"Review the mapping design for table '{entity_name}' from file: {mapping_file_path}"
        return await self.execute(task, context)
