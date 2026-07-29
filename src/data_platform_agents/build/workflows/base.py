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
    from ...core.base_agent import AgentContext, AgentResult
    from ...core.runtime import AgentRuntime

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
    model_usage: dict[str, Any] = field(default_factory=dict)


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
            "model_usage": self.model_usage,
        }


class BaseWorkflow(ABC):
    """Base class for multi-agent workflows.

    A workflow orchestrates multiple agents to complete a complex task.
    It manages the flow of data between agents and handles retries.

    Guard rails (all opt-in, off by default unless env vars are set):
        - BudgetTracker  : token + wall-clock budget (AGENT_MAX_TOKENS / AGENT_MAX_SECONDS)
        - StallDetector  : abort if successive iterations propose the same artifact
        - HITLGate       : pause for operator approval before listed agents (HITL_REQUIRE_APPROVAL)
    """

    name: str = "BaseWorkflow"
    description: str = "Base workflow class"
    max_iterations: int = 5

    def __init__(self, runtime: "AgentRuntime"):
        """Initialize the workflow.

        Args:
            runtime: The agent runtime
        """
        from ...core.guards import BudgetTracker, StallDetector

        self.runtime = runtime
        self.log = logger.bind(workflow=self.name)
        # Fresh guards per workflow execution.
        self._budget = BudgetTracker()
        self._stall = StallDetector(window=3)

    def _check_guards(self, latest_artifact: str | None = None) -> str | None:
        """Run all guards. Return abort reason if any tripped, else None.

        Args:
            latest_artifact: Canonical form of the latest iteration's output
                (e.g. regenerated YAML) for stall detection.
        """
        reason = self._budget.reason_to_abort()
        if reason:
            return reason
        if latest_artifact and self._stall.push(latest_artifact):
            return "stall detected: latest iteration is structurally identical to a recent one"
        return None

    def _record_step_tokens(self, step_tokens: int) -> None:
        """Add tokens used by a completed step to the budget tracker."""
        self._budget.add_tokens(step_tokens)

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
        result.model_usage = self.runtime.usage_snapshot(
            agent_names=[step.agent for step in result.steps]
        )

        return result
