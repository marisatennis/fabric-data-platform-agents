"""Foundry coordinator: registers the top-level agent and the workflow-as-tool.

Architecture (hybrid mode):
  - Foundry hosts the coordinator agent. Its only "thinking" job is to
    decide which workflow to launch and on which ticket. The actual
    multi-agent execution is the local Python EndToEndTableWorkflow.
  - When the Foundry agent picks the ``run_end_to_end_workflow`` tool,
    this module receives the call, instantiates the workflow, runs it
    to completion, and returns a structured summary back to Foundry.
  - Foundry owns thread state, audit, and the ADO webhook entry-point.

This module is intentionally thin -- it's a Foundry-shaped wrapper around
the existing Python code, not a re-implementation.
"""

from __future__ import annotations

import asyncio
import json
import os
from dataclasses import dataclass
from typing import Any

import structlog

from ...core.runtime import AgentRuntime
from ..workflows import EndToEndTableWorkflow

logger = structlog.get_logger()


# =============================================================================
# Foundry tool definition consumed by the Foundry agent
# =============================================================================


def build_workflow_tool_def() -> dict[str, Any]:
    """Return the JSONSchema tool definition for ``run_end_to_end_workflow``.

    Foundry agents accept function tools in the same shape as the OpenAI
    function-calling schema. Keep parameters minimal; the workflow itself
    reads the rest from environment + leased pool state.
    """
    return {
        "type": "function",
        "function": {
            "name": "run_end_to_end_workflow",
            "description": (
                "Drive a data-platform ticket end-to-end: parse the mapping file, "
                "generate the delta-gen YAML, upload it to the leased Fabric workspace "
                "pool, run the layer orchestrator, observe DQ, reconcile against the spec, "
                "and open a PR. Returns a structured summary."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "ticket_id": {
                        "type": "string",
                        "description": "ADO work item ID (numeric string).",
                    },
                    "table_name": {
                        "type": "string",
                        "description": "Target table name, e.g. 'd_contact'.",
                    },
                    "layer": {
                        "type": "string",
                        "enum": ["silver", "gold"],
                        "description": "Which medallion layer the table lives in.",
                    },
                    "run_files": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": (
                            "Optional list of specific YAML filenames the orchestrator "
                            "should scope to. Empty list runs the whole layer."
                        ),
                    },
                },
                "required": ["ticket_id", "table_name", "layer"],
            },
        },
    }


# =============================================================================
# Coordinator: bind Foundry to the local workflow
# =============================================================================


@dataclass
class FoundryConfig:
    """Resolved at startup from env."""

    project_endpoint: str        # AZURE_AI_PROJECT_ENDPOINT
    model_deployment: str        # AZURE_AI_MODEL_DEPLOYMENT (e.g. "gpt-4o")
    agent_name: str = "data-platform-coordinator"
    repo_path: str = ""

    @classmethod
    def from_env(cls) -> "FoundryConfig":
        return cls(
            project_endpoint=os.environ["AZURE_AI_PROJECT_ENDPOINT"],
            model_deployment=os.environ["AZURE_AI_MODEL_DEPLOYMENT"],
            agent_name=os.environ.get("FOUNDRY_AGENT_NAME", "data-platform-coordinator"),
            repo_path=os.environ.get("REPO_PATH", ""),
        )


_COORDINATOR_INSTRUCTIONS = """\
You are the top-level coordinator for the data platform agents.

When an Azure DevOps work item event arrives, decide whether to launch the
end-to-end workflow for that ticket. You launch it by calling the
`run_end_to_end_workflow` tool with the ticket_id, target table name, and
medallion layer. Do not analyse mapping files, write YAML, or interpret
data yourself -- the workflow's sub-agents do that.

Rules:
  - If the work item is a new-table request (User Story tagged "agent" or
    explicitly assigned to the agent SPN): launch the workflow.
  - If the work item is a bug fix (Bug type) referencing an existing
    table: launch the workflow.
  - If you cannot determine the table name or layer from the ticket,
    comment on the ticket asking the requester to add them; do NOT launch.

When the workflow returns, summarise the outcome in a single ADO comment
on the ticket. Include the PR link on success or the escalation reason
on failure.
"""


class FoundryCoordinator:
    """Manages the Foundry agent lifecycle and the tool-call dispatch."""

    def __init__(self, config: FoundryConfig | None = None):
        self.config = config or FoundryConfig.from_env()
        self.log = logger.bind(component="foundry_coordinator")
        self._project = None
        self._agent_id: str | None = None
        self._runtime = AgentRuntime()  # underlying Anthropic runtime for sub-agents

    def _ensure_project(self):
        """Lazy-create the AIProjectClient so this module imports cleanly
        without the azure-ai-projects extra installed."""
        if self._project is not None:
            return self._project
        from azure.ai.projects import AIProjectClient
        from azure.identity import DefaultAzureCredential

        self._project = AIProjectClient(
            endpoint=self.config.project_endpoint,
            credential=DefaultAzureCredential(),
        )
        return self._project

    def register_agent(self) -> str:
        """Create the Foundry agent if missing; return its ID.

        Idempotent: searches existing agents by name first. Call this once at
        deployment, persist the returned ID, and pass it to ``dispatch_ticket``.
        """
        project = self._ensure_project()
        for a in project.agents.list_agents():
            if a.name == self.config.agent_name:
                self.log.info("foundry_agent_found", agent_id=a.id, name=a.name)
                self._agent_id = a.id
                return a.id
        created = project.agents.create_agent(
            model=self.config.model_deployment,
            name=self.config.agent_name,
            instructions=_COORDINATOR_INSTRUCTIONS,
            tools=[build_workflow_tool_def()],
        )
        self.log.info("foundry_agent_created", agent_id=created.id, name=created.name)
        self._agent_id = created.id
        return created.id

    async def dispatch_ticket(self, ticket_id: str, prompt: str) -> dict[str, Any]:
        """Open a Foundry thread for ``ticket_id``, send ``prompt``, run to completion.

        Tool calls emitted by the Foundry agent are handled in-process: when it
        picks ``run_end_to_end_workflow`` we instantiate ``EndToEndTableWorkflow``
        and stream the structured result back via ``submit_tool_outputs``.
        """
        project = self._ensure_project()
        if not self._agent_id:
            self.register_agent()

        thread = project.agents.create_thread()
        project.agents.create_message(
            thread_id=thread.id,
            role="user",
            content=prompt,
        )
        run = project.agents.create_run(thread_id=thread.id, agent_id=self._agent_id)

        # Polling loop: handle requires_action / completed / failed.
        while True:
            run = project.agents.get_run(thread_id=thread.id, run_id=run.id)
            if run.status == "requires_action":
                outputs = []
                for call in run.required_action.submit_tool_outputs.tool_calls:
                    if call.function.name == "run_end_to_end_workflow":
                        args = json.loads(call.function.arguments)
                        result = await self._run_workflow(args)
                        outputs.append(
                            {"tool_call_id": call.id, "output": json.dumps(result)}
                        )
                    else:
                        outputs.append(
                            {"tool_call_id": call.id, "output": json.dumps({"error": "unknown tool"})}
                        )
                project.agents.submit_tool_outputs_to_run(
                    thread_id=thread.id, run_id=run.id, tool_outputs=outputs
                )
                continue
            if run.status in ("completed", "failed", "cancelled", "expired"):
                break
            await asyncio.sleep(2)

        # Collect the final assistant message (used by the webhook caller to
        # echo the summary back into the ADO ticket comment).
        messages = list(project.agents.list_messages(thread_id=thread.id).data)
        final = next((m for m in messages if m.role == "assistant"), None)
        final_content = (final.content[0].text.value if final and final.content else "")
        return {
            "status": run.status,
            "thread_id": thread.id,
            "summary": final_content,
        }

    async def _run_workflow(self, args: dict[str, Any]) -> dict[str, Any]:
        """Invoke the local EndToEndTableWorkflow as the Foundry tool body."""
        workflow = EndToEndTableWorkflow(self._runtime)
        result = await workflow.execute(
            request=f"Ticket {args['ticket_id']}",
            ticket_id=args["ticket_id"],
            table_name=args["table_name"],
            layer=args["layer"],
            run_files=args.get("run_files", []),
            repo_path=self.config.repo_path,
        )
        return result.to_dict()
