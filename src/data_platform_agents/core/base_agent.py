"""Base agent class for all specialized agents."""

from __future__ import annotations

import uuid
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from datetime import datetime, timezone
from enum import Enum
from typing import TYPE_CHECKING, Any

import structlog

from .trace_context import trace_step

if TYPE_CHECKING:
    from .runtime import AgentRuntime
    from .tools import Tool

logger = structlog.get_logger()


class AgentStatus(Enum):
    """Status of an agent execution."""

    PENDING = "pending"
    RUNNING = "running"
    COMPLETED = "completed"
    FAILED = "failed"
    WAITING_FOR_INPUT = "waiting_for_input"


@dataclass
class AgentContext:
    """Context passed between agents during workflow execution."""

    workflow_id: str
    parent_agent: str | None = None
    ticket_id: str | None = None
    artifacts: dict[str, Any] = field(default_factory=dict)
    metadata: dict[str, Any] = field(default_factory=dict)
    iteration: int = 0

    def with_artifact(self, key: str, value: Any) -> "AgentContext":
        """Return new context with added artifact."""
        new_artifacts = {**self.artifacts, key: value}
        return AgentContext(
            workflow_id=self.workflow_id,
            parent_agent=self.parent_agent,
            ticket_id=self.ticket_id,
            artifacts=new_artifacts,
            metadata=self.metadata,
            iteration=self.iteration,
        )


@dataclass
class AgentResult:
    """Result from an agent execution."""

    agent_name: str
    status: AgentStatus
    output: Any = None
    error: str | None = None
    artifacts: dict[str, Any] = field(default_factory=dict)
    tokens_used: int = 0
    duration_ms: int = 0
    timestamp: datetime = field(default_factory=lambda: datetime.now(timezone.utc))

    @property
    def success(self) -> bool:
        """Whether the execution was successful."""
        return self.status == AgentStatus.COMPLETED


class BaseAgent(ABC):
    """Base class for all agents in the system.

    Each agent has:
    - A persona (system prompt) defining its role
    - A set of tools it can use
    - Methods to execute tasks

    Subclasses implement the `execute` method with domain-specific logic.
    """

    name: str = "BaseAgent"
    description: str = "Base agent class"

    def __init__(self, runtime: "AgentRuntime"):
        """Initialize the agent with a runtime.

        Args:
            runtime: The agent runtime providing model access and tools
        """
        self.runtime = runtime
        self.agent_id = f"{self.name}_{uuid.uuid4().hex[:8]}"
        self.log = logger.bind(agent=self.name, agent_id=self.agent_id)
        self._tools: list[Tool] = []
        self._setup_tools()

    @property
    @abstractmethod
    def system_prompt(self) -> str:
        """The system prompt defining this agent's persona and capabilities."""
        ...

    @abstractmethod
    def _setup_tools(self) -> None:
        """Register tools available to this agent."""
        ...

    @abstractmethod
    async def execute(self, task: str, context: AgentContext) -> AgentResult:
        """Execute a task with the given context.

        Args:
            task: The task description or instruction
            context: Execution context with artifacts and metadata

        Returns:
            AgentResult with output and status
        """
        ...

    def register_tool(self, tool: "Tool") -> None:
        """Register a tool for this agent to use."""
        self._tools.append(tool)
        self.log.debug("registered_tool", tool_name=tool.name)

    async def _call_model(
        self,
        messages: list[dict[str, str]],
        tools: list[dict] | None = None,
    ) -> dict[str, Any]:
        """Call the underlying model through the runtime.

        Args:
            messages: Conversation messages
            tools: Tool definitions for function calling

        Returns:
            Model response
        """
        config = self.runtime.get_agent_config(self.name.lower())
        with trace_step(agent=self.name):
            return await self.runtime.call_model(
                messages=messages,
                model=config.get("model", "claude-sonnet-4-20250514"),
                temperature=config.get("temperature", 0.2),
                max_tokens=config.get("max_tokens", 4096),
                tools=tools,
                agent=self.name,
            )

    async def _execute_tool(self, tool_name: str, arguments: dict[str, Any]) -> Any:
        """Execute a tool by name.

        Args:
            tool_name: Name of the tool to execute
            arguments: Arguments to pass to the tool

        Returns:
            Tool execution result
        """
        for tool in self._tools:
            if tool.name == tool_name:
                self.log.info("executing_tool", tool_name=tool_name)
                return await tool.execute(**arguments)

        raise ValueError(f"Tool not found: {tool_name}")

    def _build_tool_definitions(self) -> list[dict]:
        """Build tool definitions for the model (Claude format)."""
        return [tool.to_claude_schema() for tool in self._tools]
