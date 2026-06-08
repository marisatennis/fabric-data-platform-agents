"""Azure AI Foundry integration for the data platform agents.

Per the productionization plan we run a *hybrid*: Foundry hosts the
top-level coordinator agent and the ADO webhook entry point. Sub-agents
remain Anthropic-backed Python, invoked through the EndToEndTableWorkflow
which the Foundry coordinator calls as a tool.

Modules:
  - coordinator: registers the Foundry agent and the workflow-as-tool
  - webhook:     FastAPI endpoint that accepts ADO work-item events and
                 dispatches them to a Foundry thread
"""

from .coordinator import FoundryCoordinator, build_workflow_tool_def

__all__ = ["FoundryCoordinator", "build_workflow_tool_def"]
