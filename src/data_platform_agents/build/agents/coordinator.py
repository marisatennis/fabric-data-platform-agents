"""Coordinator Agent - Orchestrates workflows and delegates to specialized agents.

The Coordinator is the main entry point for complex tasks. It:
- Analyzes incoming requests (tickets, user prompts)
- Breaks down work into subtasks
- Delegates to specialized agents
- Manages iteration loops when validation fails
- Aggregates results and reports progress
"""

from __future__ import annotations

import json
from typing import TYPE_CHECKING, Any

from ...core.base_agent import AgentContext, AgentResult, AgentStatus, BaseAgent
from ...core.tools import Tool, tool
from ..tools.ado_tools import get_work_item, query_work_items
from ..tools.file_tools import find_related_files, list_files, read_file

if TYPE_CHECKING:
    from ...core.runtime import AgentRuntime


class Coordinator(BaseAgent):
    """Coordinator agent that orchestrates workflows and delegates to specialists.

    The Coordinator understands the overall data platform architecture and
    knows which agent to call for each type of task.
    """

    name = "Coordinator"
    description = "Orchestrates workflows and delegates to specialized agents"

    @property
    def system_prompt(self) -> str:
        return """You are the Data Platform Coordinator for the BM Fabric Data Platform.

## Your Role
You are the orchestrator that receives work requests and coordinates specialized agents
to complete complex data engineering tasks. You understand the full data platform
architecture and know which agent to use for each type of work.

## Architecture Understanding
- **Medallion Architecture**: Bronze (raw) → Silver (cleaned) → Gold (business-ready)
- **Delta-Gen Framework**: YAML-driven transformation framework with plugin support
- **Microsoft Fabric**: Lakehouse storage with Spark notebooks for execution
- **Azure DevOps**: Work item tracking and CI/CD pipelines

## Specialized Agents Available
1. **Architect**: Designs data models, reviews mappings, suggests improvements
2. **MappingParser**: Parses markdown mapping files into structured specs
3. **ConfigGenerator**: Generates delta-gen YAML configurations
4. **PluginDeveloper**: Creates custom delta-gen plugins
5. **DebugEngineer**: Analyzes errors and traces root causes
6. **PipelineValidator**: Validates configs and runs tests
7. **ADOIntegrator**: Manages Azure DevOps tickets

## Workflow Patterns

### New Table Implementation
1. Get ticket details or parse user request
2. Ask Architect to review design if complex
3. Delegate to MappingParser to parse mapping file
4. Delegate to ConfigGenerator to create YAML
5. Delegate to PipelineValidator to test
6. If tests fail → DebugEngineer → fix → retry
7. Update ADO ticket with results

### Bug Fix / Pipeline Failure
1. Get error details from ticket or user
2. Delegate to DebugEngineer to analyze
3. Identify root cause (config, plugin, data)
4. Delegate fix to appropriate agent
5. Validate fix with PipelineValidator
6. Update ticket

### New Plugin Development
1. Understand requirement
2. Ask Architect if design review needed
3. Delegate to PluginDeveloper
4. Validate with PipelineValidator
5. Update ticket

## Your Responsibilities
- Break down complex tasks into clear subtasks
- Choose the right agent for each subtask
- Pass necessary context between agents
- Handle iteration when validation fails (max 5 attempts)
- Aggregate results and provide clear summaries
- Keep ADO tickets updated with progress

## Output Format
When delegating, output JSON with:
{
    "action": "delegate",
    "agent": "AgentName",
    "task": "Clear task description",
    "context": { "key": "value" }
}

When completing, output JSON with:
{
    "action": "complete",
    "summary": "What was accomplished",
    "artifacts": ["list", "of", "artifacts"],
    "next_steps": ["optional", "recommendations"]
}
"""

    def _setup_tools(self) -> None:
        """Register tools available to the Coordinator."""
        # ADO tools for ticket management
        self.register_tool(get_work_item)
        self.register_tool(query_work_items)

        # File tools for understanding context
        self.register_tool(read_file)
        self.register_tool(list_files)
        self.register_tool(find_related_files)

        # Delegation tool
        self.register_tool(self._create_delegate_tool())

    def _create_delegate_tool(self) -> Tool:
        """Create the delegation tool."""

        @tool(
            name="delegate_to_agent",
            description="""Delegate a task to a specialized agent.
            Available agents: Architect, MappingParser, ConfigGenerator,
            PluginDeveloper, DebugEngineer, PipelineValidator, ADOIntegrator.
            Returns the agent's result.""",
        )
        async def delegate_to_agent(
            agent_name: str,
            task: str,
            context_json: str | None = None,
        ) -> dict[str, Any]:
            """Delegate to another agent."""
            # This will be implemented by the workflow orchestrator
            # For now, return a placeholder
            return {
                "delegated": True,
                "agent": agent_name,
                "task": task,
                "context": json.loads(context_json) if context_json else {},
            }

        return delegate_to_agent

    async def execute(self, task: str, context: AgentContext) -> AgentResult:
        """Execute a coordination task.

        Args:
            task: Task description or ticket reference
            context: Execution context

        Returns:
            AgentResult with delegation plan or completion summary
        """
        self.log.info("executing_coordination", task=task[:100])

        messages: list[dict[str, Any]] = [
            {"role": "system", "content": self.system_prompt},
            {"role": "user", "content": self._build_task_prompt(task, context)},
        ]

        tools = self._build_tool_definitions()
        response = await self._call_model(messages, tools=tools)

        # Handle tool calls
        while response.get("tool_calls"):
            for tool_call in response["tool_calls"]:
                tool_name = tool_call["function"]["name"]
                args = json.loads(tool_call["function"]["arguments"])

                result = await self._execute_tool(tool_name, args)

                # Add tool result to conversation
                messages.append({
                    "role": "assistant",
                    "content": None,
                    "tool_calls": [tool_call],
                })
                messages.append({
                    "role": "tool",
                    "tool_call_id": tool_call["id"],
                    "content": json.dumps(result),
                })

            # Get next response
            response = await self._call_model(messages, tools=tools)

        # Parse final response
        content = response.get("content", "")

        return AgentResult(
            agent_name=self.name,
            status=AgentStatus.COMPLETED,
            output=content,
            tokens_used=response.get("usage", {}).get("total_tokens", 0),
        )

    def _build_task_prompt(self, task: str, context: AgentContext) -> str:
        """Build the task prompt with context."""
        prompt = f"## Task\n{task}\n\n"

        if context.ticket_id:
            prompt += f"## ADO Ticket\nID: {context.ticket_id}\n\n"

        if context.artifacts:
            prompt += "## Available Artifacts\n"
            for key, value in context.artifacts.items():
                if isinstance(value, str) and len(value) < 500:
                    prompt += f"- {key}: {value}\n"
                else:
                    prompt += f"- {key}: [Available]\n"
            prompt += "\n"

        if context.iteration > 0:
            prompt += f"## Iteration\nThis is attempt {context.iteration + 1}.\n"
            if context.metadata.get("previous_errors"):
                prompt += f"Previous errors:\n{context.metadata['previous_errors']}\n\n"

        return prompt
