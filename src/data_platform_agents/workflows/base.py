"""Base workflow class for multi-agent orchestration."""

from __future__ import annotations

import uuid
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from datetime import datetime, timezone
from enum import Enum
from typing import TYPE_CHECKING, Any

import structlog

if TYPE_CHECKING:
    from ..core.base_agent import AgentContext, AgentResult
    from ..core.runtime import AgentRuntime

logger = structlog.get_logger()


class WorkflowStatus(Enum):
    """Status of a workflow execution."""

    PENDING = "pending"
    RUNNING = "running"
    COMPLETED = "completed"
    FAILED = "failed"
    CANCELLED = "cancelled"


@dataclass
class WorkflowStep:
    """A step in the workflow execution."""

    name: str
    agent: str
    status: WorkflowStatus = WorkflowStatus.PENDING
    result: Any = None
    error: str | None = None
    duration_ms: int = 0
    started_at: datetime | None = None
    completed_at: datetime | None = None


@dataclass
class WorkflowResult:
    """Result from a workflow execution."""

    workflow_id: str
    workflow_type: str
    status: WorkflowStatus
    steps: list[WorkflowStep] = field(default_factory=list)
    artifacts: dict[str, Any] = field(default_factory=dict)
    error: str | None = None
    total_duration_ms: int = 0
    started_at: datetime | None = None
    completed_at: datetime | None = None

    @property
    def success(self) -> bool:
        """Whether the workflow completed successfully."""
        return self.status == WorkflowStatus.COMPLETED

    def to_dict(self) -> dict[str, Any]:
        """Convert to dictionary."""
        return {
            "workflow_id": self.workflow_id,
            "workflow_type": self.workflow_type,
            "status": self.status.value,
            "success": self.success,
            "steps": [
                {
                    "name": s.name,
                    "agent": s.agent,
                    "status": s.status.value,
                    "error": s.error,
                    "duration_ms": s.duration_ms,
                }
                for s in self.steps
            ],
            "artifacts": list(self.artifacts.keys()),
            "error": self.error,
            "total_duration_ms": self.total_duration_ms,
        }


class BaseWorkflow(ABC):
    """Base class for multi-agent workflows.

    A workflow orchestrates multiple agents to complete a complex task.
    It manages the flow of data between agents and handles retries.
    """

    name: str = "BaseWorkflow"
    description: str = "Base workflow class"
    max_iterations: int = 5

    def __init__(self, runtime: "AgentRuntime"):
        """Initialize the workflow.

        Args:
            runtime: The agent runtime
        """
        self.runtime = runtime
        self.log = logger.bind(workflow=self.name)

    @abstractmethod
    async def execute(
        self,
        request: str,
        ticket_id: str | None = None,
        **kwargs: Any,
    ) -> WorkflowResult:
        """Execute the workflow.

        Args:
            request: The workflow request/task
            ticket_id: Optional ADO ticket ID
            **kwargs: Additional workflow-specific parameters

        Returns:
            WorkflowResult with status and artifacts
        """
        ...

    def _create_result(self, workflow_type: str) -> WorkflowResult:
        """Create a new workflow result."""
        return WorkflowResult(
            workflow_id=f"{self.name}_{uuid.uuid4().hex[:8]}",
            workflow_type=workflow_type,
            status=WorkflowStatus.PENDING,
            started_at=datetime.now(timezone.utc),
        )

    def _add_step(
        self,
        result: WorkflowResult,
        name: str,
        agent: str,
    ) -> WorkflowStep:
        """Add a step to the workflow result."""
        step = WorkflowStep(
            name=name,
            agent=agent,
            status=WorkflowStatus.RUNNING,
            started_at=datetime.now(timezone.utc),
        )
        result.steps.append(step)
        return step

    def _complete_step(
        self,
        step: WorkflowStep,
        agent_result: "AgentResult",
    ) -> None:
        """Complete a workflow step."""
        step.completed_at = datetime.now(timezone.utc)
        if step.started_at:
            step.duration_ms = int(
                (step.completed_at - step.started_at).total_seconds() * 1000
            )

        if agent_result.success:
            step.status = WorkflowStatus.COMPLETED
            step.result = agent_result.output
        else:
            step.status = WorkflowStatus.FAILED
            step.error = agent_result.error

    def _finalize_result(
        self,
        result: WorkflowResult,
        success: bool,
        error: str | None = None,
    ) -> WorkflowResult:
        """Finalize the workflow result."""
        result.completed_at = datetime.now(timezone.utc)
        if result.started_at:
            result.total_duration_ms = int(
                (result.completed_at - result.started_at).total_seconds() * 1000
            )

        result.status = WorkflowStatus.COMPLETED if success else WorkflowStatus.FAILED
        result.error = error

        return result
