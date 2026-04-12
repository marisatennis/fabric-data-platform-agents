"""ADO Integrator Agent - Manages Azure DevOps tickets and work items.

The ADO Integrator handles:
- Creating work items for new implementations
- Updating ticket status based on progress
- Linking PRs to work items
- Adding comments with progress updates
- Creating sub-tasks for complex work
"""

from __future__ import annotations

import json
from typing import TYPE_CHECKING, Any

from ..core.base_agent import AgentContext, AgentResult, AgentStatus, BaseAgent
from ..tools.ado_tools import (
    add_work_item_comment,
    create_work_item,
    get_work_item,
    link_pr_to_work_item,
    query_work_items,
    update_work_item,
)

if TYPE_CHECKING:
    from ..core.runtime import AgentRuntime


class ADOIntegrator(BaseAgent):
    """ADO Integrator agent that manages Azure DevOps work items.

    Specializes in:
    - Work item creation and updates
    - Progress tracking
    - PR linking
    - Sub-task management
    """

    name = "ADOIntegrator"
    description = "Manages Azure DevOps tickets and work items"

    @property
    def system_prompt(self) -> str:
        return """You are the ADO Integrator for the BM Fabric Data Platform.

## Your Role
You manage Azure DevOps work items to track data platform implementation work.
You create tickets, update statuses, link PRs, and maintain clear documentation.

## Work Item Types

### User Story
For new feature implementations:
- New table creation (dimension/fact)
- New data source integration
- New pipeline development

### Bug
For pipeline failures and fixes:
- Notebook execution errors
- Data quality issues
- Schema problems

### Task
For sub-tasks under stories/bugs:
- Parse mapping file
- Generate YAML config
- Create plugin
- Run validation
- Deploy to environment

## Work Item States

### Standard Flow
New → Active → In Progress → Resolved → Closed

Use these transitions:
- **New → Active**: Work has been assigned/started
- **Active → In Progress**: Implementation in progress
- **In Progress → Resolved**: Implementation complete, ready for review
- **Resolved → Closed**: Verified and deployed

## Tagging Convention

Always add relevant tags:
- `data-platform` - All data platform work
- `automated` - Created by agents
- `gold-layer` / `silver-layer` - Layer-specific
- `dimension` / `fact` - Table type
- `pipeline-failure` - For bugs
- `priority-high` - Urgent items

## Comment Templates

### Progress Update
```
## Agent Progress Update

**Status:** In Progress
**Agent:** [Agent Name]
**Timestamp:** [ISO timestamp]

### Completed
- [x] Parsed mapping file
- [x] Generated YAML configuration

### In Progress
- [ ] Validating configuration
- [ ] Running integration tests

### Artifacts Created
- `datalake/inputs/gold/dimension/d_contact.yaml`
```

### Completion Update
```
## Implementation Complete

**Agent:** ConfigGenerator
**Duration:** 45 seconds

### Summary
Successfully generated delta-gen YAML configuration for d_contact dimension.

### Artifacts
- **YAML Config:** `datalake/inputs/gold/dimension/d_contact.yaml`
- **Validation:** Passed all checks

### Next Steps
- Review generated configuration
- Merge PR when approved
- Deploy to development environment
```

### Error Report
```
## Pipeline Failure Analysis

**Agent:** DebugEngineer
**Error Category:** Schema Error

### Root Cause
Column 'contact_email' was renamed to 'email_address' in source table.

### Recommended Fix
Update YAML config line 45:
```yaml
# Before
column: contact_email
# After
column: email_address
```

### Related Files
- `datalake/inputs/silver/salesforce/contact.yaml`
```

## Sub-task Creation

When breaking down work, create tasks like:
1. "Parse mapping file: D_Contact.MD"
2. "Generate YAML: d_contact"
3. "Validate configuration"
4. "Run integration tests"
5. "Create PR for review"

## PR Linking

When linking PRs:
- Add comment explaining the changes
- Include relevant file paths
- Reference the original ticket

## Output Format

When executing actions, report:
```json
{
    "action": "create" | "update" | "comment" | "link_pr",
    "work_item_id": 12345,
    "success": true,
    "details": {
        "field": "value"
    }
}
```
"""

    def _setup_tools(self) -> None:
        """Register tools available to the ADO Integrator."""
        self.register_tool(create_work_item)
        self.register_tool(get_work_item)
        self.register_tool(update_work_item)
        self.register_tool(query_work_items)
        self.register_tool(add_work_item_comment)
        self.register_tool(link_pr_to_work_item)

    async def execute(self, task: str, context: AgentContext) -> AgentResult:
        """Execute an ADO integration task.

        Args:
            task: ADO operation request
            context: Execution context

        Returns:
            AgentResult with operation results
        """
        self.log.info("executing_ado", task=task[:100])

        messages: list[dict[str, Any]] = [
            {"role": "system", "content": self.system_prompt},
            {"role": "user", "content": self._build_ado_prompt(task, context)},
        ]

        tools = self._build_tool_definitions()
        response = await self._call_model(messages, tools=tools)

        # Handle tool calls
        max_iterations = 5
        iteration = 0
        actions_taken = []

        while response.get("tool_calls") and iteration < max_iterations:
            iteration += 1
            for tool_call in response["tool_calls"]:
                tool_name = tool_call["function"]["name"]
                args = json.loads(tool_call["function"]["arguments"])

                try:
                    result = await self._execute_tool(tool_name, args)
                    result_str = json.dumps(result) if isinstance(result, (dict, list)) else str(result)
                    actions_taken.append({
                        "tool": tool_name,
                        "args": args,
                        "result": result,
                    })
                except Exception as e:
                    result_str = f"Error: {e}"
                    actions_taken.append({
                        "tool": tool_name,
                        "args": args,
                        "error": str(e),
                    })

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

        return AgentResult(
            agent_name=self.name,
            status=AgentStatus.COMPLETED,
            output=content,
            artifacts={"actions": actions_taken},
            tokens_used=response.get("usage", {}).get("total_tokens", 0),
        )

    def _build_ado_prompt(self, task: str, context: AgentContext) -> str:
        """Build the ADO prompt."""
        prompt = f"## Request\n{task}\n\n"

        if context.ticket_id:
            prompt += f"## Current Ticket\nID: {context.ticket_id}\n\n"

        if "workflow_status" in context.artifacts:
            prompt += f"## Workflow Status\n{context.artifacts['workflow_status']}\n\n"

        if "artifacts_created" in context.artifacts:
            prompt += f"## Artifacts Created\n"
            for artifact in context.artifacts["artifacts_created"]:
                prompt += f"- {artifact}\n"
            prompt += "\n"

        if "errors" in context.artifacts:
            prompt += f"## Errors Encountered\n{context.artifacts['errors']}\n\n"

        return prompt

    async def create_implementation_ticket(
        self,
        title: str,
        table_name: str,
        layer: str,
        mapping_file: str,
        context: AgentContext | None = None,
    ) -> AgentResult:
        """Create a ticket for a new table implementation.

        Args:
            title: Ticket title
            table_name: Name of the table
            layer: gold/silver/bronze
            mapping_file: Path to mapping file
            context: Execution context

        Returns:
            AgentResult with created ticket info
        """
        ctx = context or AgentContext(workflow_id="ado")

        description = f"""
## New Table Implementation

**Table:** {table_name}
**Layer:** {layer}
**Mapping File:** {mapping_file}

### Tasks
- [ ] Parse mapping file
- [ ] Generate YAML configuration
- [ ] Validate configuration
- [ ] Run integration tests
- [ ] Create PR

### Acceptance Criteria
- YAML configuration passes validation
- Integration tests pass
- Code review approved
"""

        task = f"""Create a User Story for implementing table '{table_name}':
- Title: {title}
- Description: {description}
- Tags: data-platform, automated, {layer}-layer
"""
        return await self.execute(task, ctx)

    async def update_progress(
        self,
        ticket_id: int,
        status: str,
        completed_tasks: list[str],
        in_progress_tasks: list[str],
        artifacts: list[str] | None = None,
        context: AgentContext | None = None,
    ) -> AgentResult:
        """Update ticket with progress.

        Args:
            ticket_id: Work item ID
            status: Current status
            completed_tasks: List of completed tasks
            in_progress_tasks: List of in-progress tasks
            artifacts: List of created artifacts
            context: Execution context

        Returns:
            AgentResult
        """
        ctx = context or AgentContext(workflow_id="ado", ticket_id=str(ticket_id))

        completed_str = "\n".join(f"- [x] {t}" for t in completed_tasks)
        in_progress_str = "\n".join(f"- [ ] {t}" for t in in_progress_tasks)
        artifacts_str = "\n".join(f"- {a}" for a in (artifacts or []))

        comment = f"""## Agent Progress Update

**Status:** {status}

### Completed
{completed_str}

### In Progress
{in_progress_str}

### Artifacts
{artifacts_str if artifacts else "None yet"}
"""

        task = f"Add progress comment to ticket {ticket_id} and update state to '{status}'"
        ctx = ctx.with_artifact("comment", comment)

        return await self.execute(task, ctx)
