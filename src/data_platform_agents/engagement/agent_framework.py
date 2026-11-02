"""Microsoft Agent Framework envelope for the engagement graph (#60430).

Framework checkpoints carry only engagement/run identity plus the JSON routing
state. Immutable domain artifacts remain in an ``ArtifactStore`` and runtime
source connectors are re-supplied when a worker builds or resumes the graph.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any

from agent_framework import (
    Executor,
    InMemoryCheckpointStorage,
    WorkflowBuilder,
    handler,
    response_handler,
)
from agent_framework import WorkflowContext as FrameworkContext

from ..discovery.schemas import RequirementsCatalog
from .approvals import ApprovalDecision, ApprovalPolicy, ApprovalRequest
from .build_execution import TableBuildRunner
from .workflow import (
    EngagementRunState,
    EngagementStage,
    EngagementWorkflow,
    RunStatus,
    SourceBinding,
)


@dataclass
class EngagementFrameworkState:
    """Checkpoint-safe framework message; domain payloads stay in artifact storage."""

    engagement_id: str
    run_id: str
    state_json: str

    @classmethod
    def from_run(cls, state: EngagementRunState) -> EngagementFrameworkState:
        return cls(
            engagement_id=state.engagement_id,
            run_id=state.run_id,
            state_json=state.model_dump_json(),
        )

    def run_state(self) -> EngagementRunState:
        return EngagementRunState.model_validate_json(self.state_json)


Step = Callable[[EngagementRunState], Awaitable[EngagementRunState | None] | None]


class EngagementStageExecutor(Executor):
    """Adapt one existing typed domain stage to an Agent Framework executor."""

    def __init__(
        self,
        *,
        id: str,
        step: Step,
        expected_stage: EngagementStage,
        final: bool = False,
    ) -> None:
        super().__init__(id=id)
        self.step = step
        self.expected_stage = expected_stage
        self.final = final

    @handler
    async def handle(
        self,
        message: EngagementFrameworkState,
        ctx: FrameworkContext[EngagementFrameworkState, EngagementFrameworkState],
    ) -> None:
        state = message.run_state()
        if state.stage != self.expected_stage:
            raise RuntimeError(
                f"executor {self.id} expected {self.expected_stage.value}, "
                f"got {state.stage.value}"
            )
        outcome = self.step(state)
        if hasattr(outcome, "__await__"):
            outcome = await outcome  # type: ignore[misc]
        state = outcome or state
        checkpoint_message = EngagementFrameworkState.from_run(state)
        if state.status in (RunStatus.BLOCKED, RunStatus.FAILED) or self.final:
            await ctx.yield_output(checkpoint_message)
        else:
            await ctx.send_message(checkpoint_message)


class BuildApprovalExecutor(Executor):
    """Persist an approval request and let Agent Framework suspend the run."""

    def __init__(self, workflow: EngagementWorkflow, policy: ApprovalPolicy) -> None:
        super().__init__(id="approve_build")
        self.workflow = workflow
        self.policy = policy

    @handler
    async def handle(
        self,
        message: EngagementFrameworkState,
        ctx: FrameworkContext[EngagementFrameworkState, EngagementFrameworkState],
    ) -> None:
        state = message.run_state()
        if state.stage != EngagementStage.BUILD_PLANNED:
            raise RuntimeError("build approval requires a persisted build plan")
        request = self.workflow.request_build_approval(state, self.policy)
        await ctx.request_info(
            request,
            ApprovalDecision,
            request_id=request.approval_id,
        )

    @response_handler(
        request=ApprovalRequest,
        response=ApprovalDecision,
        output=EngagementFrameworkState,
        workflow_output=EngagementFrameworkState,
    )
    async def handle_response(
        self,
        original_request,
        response,
        ctx,
    ) -> None:
        state = self.workflow.store.load_state(
            original_request.engagement_id,
            original_request.run_id,
            EngagementRunState,
        )
        state = self.workflow.record_build_approval(state, response)
        message = EngagementFrameworkState.from_run(state)
        if state.status == RunStatus.RUNNING:
            await ctx.send_message(message)
        else:
            await ctx.yield_output(message)


def build_engagement_workflow(
    workflow: EngagementWorkflow,
    *,
    source_bindings: list[SourceBinding],
    metadata: dict[str, Any] | None = None,
    checkpoint_storage: Any | None = None,
    build_runner: TableBuildRunner | None = None,
    approval_policy: ApprovalPolicy | None = None,
):
    """Build the explicit graph, optionally crossing the Fabric side-effect boundary."""
    metadata = metadata or {}
    profile = EngagementStageExecutor(
        id="profile_sources",
        expected_stage=EngagementStage.CATALOG_ACCEPTED,
        step=lambda state: workflow._profile(state, source_bindings, metadata),
    )
    model = EngagementStageExecutor(
        id="build_logical_model",
        expected_stage=EngagementStage.SOURCES_PROFILED,
        step=lambda state: workflow._model(state, metadata),
    )
    mapping = EngagementStageExecutor(
        id="create_mappings",
        expected_stage=EngagementStage.MODELLED,
        step=lambda state: workflow._map(state, metadata),
    )
    planning = EngagementStageExecutor(
        id="plan_build",
        expected_stage=EngagementStage.MAPPED,
        step=lambda state: (
            _finish_plan(workflow, state)
            if build_runner is None
            else _plan_for_execution(workflow, state)
        ),
        final=build_runner is None,
    )
    executors = [profile, model, mapping, planning]
    approval = None
    if approval_policy is not None:
        if build_runner is None:
            raise ValueError("build approval requires a build runner")
        approval = BuildApprovalExecutor(workflow, approval_policy)
        executors.append(approval)
    build = None
    if build_runner is not None:
        build = EngagementStageExecutor(
            id="execute_build_plan",
            expected_stage=EngagementStage.BUILD_PLANNED,
            step=lambda state: _finish_build(workflow, state, build_runner),
            final=True,
        )
        executors.append(build)
    builder = WorkflowBuilder(
        name=(
            "engagement-discovery-modelling-approved-build-v3"
            if approval is not None
            else "engagement-discovery-modelling-build-v2"
            if build_runner is not None
            else "engagement-discovery-modelling-build-plan-v1"
        ),
        start_executor=profile,
        checkpoint_storage=checkpoint_storage or InMemoryCheckpointStorage(),
        output_from=executors,
    )
    builder.add_edge(profile, model)
    builder.add_edge(model, mapping)
    builder.add_edge(mapping, planning)
    if approval is not None and build is not None:
        builder.add_edge(planning, approval)
        builder.add_edge(approval, build)
    elif build is not None:
        builder.add_edge(planning, build)
    return builder.build()


def _plan_for_execution(
    workflow: EngagementWorkflow, state: EngagementRunState
) -> EngagementRunState:
    workflow._plan_build(state)
    return state


async def _finish_build(
    workflow: EngagementWorkflow,
    state: EngagementRunState,
    runner: TableBuildRunner,
) -> EngagementRunState:
    outcome = await workflow._execute_build_plan(state, runner)
    state = outcome or state
    if state.status == RunStatus.RUNNING:
        state.status = RunStatus.COMPLETED
        workflow.store.save_state(state)
    return state


def _finish_plan(
    workflow: EngagementWorkflow, state: EngagementRunState
) -> EngagementRunState:
    workflow._plan_build(state)
    state.status = RunStatus.COMPLETED
    workflow.store.save_state(state)
    return state


async def run_engagement_workflow(
    workflow: EngagementWorkflow,
    *,
    source_bindings: list[SourceBinding],
    catalog: RequirementsCatalog | None = None,
    engagement_id: str | None = None,
    run_id: str | None = None,
    ticket_id: str | None = None,
    metadata: dict[str, Any] | None = None,
    checkpoint_storage: Any | None = None,
    checkpoint_id: str | None = None,
    build_runner: TableBuildRunner | None = None,
    approval_policy: ApprovalPolicy | None = None,
    approval_response: ApprovalDecision | None = None,
) -> EngagementRunState:
    """Start or resume the framework graph and return its persisted domain state."""
    graph = build_engagement_workflow(
        workflow,
        source_bindings=source_bindings,
        metadata=metadata,
        checkpoint_storage=checkpoint_storage,
        build_runner=build_runner,
        approval_policy=approval_policy,
    )
    initial: EngagementFrameworkState | None
    if checkpoint_id:
        initial = None
    else:
        if catalog is None or engagement_id is None:
            raise ValueError("catalog and engagement_id are required for a new run")
        prepared = workflow.prepare(
            engagement_id=engagement_id,
            catalog=catalog,
            run_id=run_id,
            ticket_id=ticket_id,
        )
        if prepared.status == RunStatus.BLOCKED:
            return prepared
        initial = EngagementFrameworkState.from_run(prepared)

    final: EngagementFrameworkState | None = None
    waiting = False
    responses = (
        {approval_response.approval_id: approval_response}
        if approval_response is not None
        else None
    )
    async for event in graph.run(
        initial,
        stream=True,
        checkpoint_id=checkpoint_id,
        checkpoint_storage=checkpoint_storage,
        responses=responses,
    ):
        if event.type == "output":
            final = event.data
        elif event.type == "request_info":
            waiting = True
    if final is None:
        if waiting:
            if engagement_id is None or run_id is None:
                raise RuntimeError("waiting workflow has no engagement/run identity")
            return workflow.store.load_state(
                engagement_id, run_id, EngagementRunState
            )
        raise RuntimeError("engagement workflow completed without an output event")
    return final.run_state()
