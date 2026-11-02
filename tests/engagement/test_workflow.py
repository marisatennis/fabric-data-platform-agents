"""Engagement graph contract tests (#60429)."""

from __future__ import annotations

import asyncio
from datetime import timedelta
from unittest.mock import AsyncMock, MagicMock

import pytest
from agent_framework import FileCheckpointStorage

pytest_plugins = ["tests.modelling.conftest"]

from data_platform_agents.engagement import (
    ApprovalDecision,
    ApprovalOutcome,
    ApprovalPolicy,
    ApprovalRequest,
    BuildPlan,
    BuildReceiptPackage,
    EngagementWorkflow,
    FileArtifactStore,
    SourceBinding,
    TableBuildResult,
    run_engagement_workflow,
)
from data_platform_agents.engagement.workflow import EngagementStage, RunStatus
from data_platform_agents.modelling.schemas.mapping_spec import (
    MappingSpec,
    MappingSpecPackage,
)


def _approved(catalog):
    frontmatter = catalog.frontmatter.model_copy(update={"status": "approved"})
    return catalog.model_copy(update={"frontmatter": frontmatter})


def _checkpoint_store(path):
    return FileCheckpointStorage(
        path,
        allowed_checkpoint_types=[
            "data_platform_agents.engagement.agent_framework:EngagementFrameworkState",
            "data_platform_agents.engagement.approvals:ApprovalRequest",
            "data_platform_agents.engagement.approvals:ApprovalDecision",
        ],
    )


class _BuildRunner:
    def __init__(self, *, fail_on_call: int | None = None, verified: bool = True):
        self.fail_on_call = fail_on_call
        self.verified = verified
        self.calls = []

    async def execute(self, request):
        self.calls.append(request)
        if self.fail_on_call == len(self.calls):
            return TableBuildResult(succeeded=False, detail="Fabric run failed")
        return TableBuildResult(
            succeeded=True,
            verified=self.verified,
            external_run_id=f"fabric-{len(self.calls)}",
            evidence={"validation": "passed"} if self.verified else {},
        )


class _ConcurrentBuildRunner:
    def __init__(self):
        self.active = 0
        self.max_active = 0
        self.events = []

    async def execute(self, request):
        self.events.append(("start", request.target_id))
        self.active += 1
        self.max_active = max(self.max_active, self.active)
        await asyncio.sleep(0.01)
        self.active -= 1
        self.events.append(("finish", request.target_id))
        return TableBuildResult(
            succeeded=True,
            verified=True,
            external_run_id=f"fabric-{request.table_name}",
            evidence={"validation": "passed"},
        )


@pytest.mark.asyncio
async def test_graph_persists_every_suite_handoff_and_build_plan(
    tmp_path,
    mock_runtime,
    catalog,
    crm_source,
    custodian_source,
    reference_source,
):
    store = FileArtifactStore(tmp_path)
    workflow = EngagementWorkflow(mock_runtime, store)

    result = await workflow.start(
        engagement_id="meridian",
        run_id="run-1",
        ticket_id="60450",
        catalog=_approved(catalog),
        source_bindings=[
            SourceBinding("S-001", crm_source),
            SourceBinding("S-002", custodian_source),
            SourceBinding("S-003", reference_source),
        ],
    )

    assert result.status == RunStatus.COMPLETED
    assert result.stage == EngagementStage.BUILD_PLANNED
    assert result.completed_nodes == [
        "catalog_approval_gate",
        "profile_sources",
        "build_logical_model",
        "create_mappings",
        "plan_build",
    ]
    assert {
        "catalog",
        "profiles",
        "logical_model",
        "mapping_package",
        "mapping_files",
        "build_plan",
    } <= set(result.artifacts)
    for ref in result.artifacts.values():
        assert ref.content_hash.startswith("sha256:")
        assert ref.engagement_id == "meridian"
        assert ref.run_id == "run-1"
        assert ref.ticket_id == "60450"
    assert store.state_path("meridian", "run-1").exists()


@pytest.mark.asyncio
async def test_unapproved_catalog_blocks_before_profiling(
    tmp_path, mock_runtime, catalog, crm_source
):
    workflow = EngagementWorkflow(mock_runtime, FileArtifactStore(tmp_path))
    result = await workflow.start(
        engagement_id="meridian",
        run_id="draft",
        catalog=catalog,
        source_bindings=[SourceBinding("S-001", crm_source)],
    )

    assert result.status == RunStatus.BLOCKED
    assert result.stage == EngagementStage.CREATED
    assert result.completed_nodes == []
    assert "catalog must be approved" in (result.error or "")


@pytest.mark.asyncio
async def test_source_coverage_gate_names_missing_and_extra_bindings(
    tmp_path, mock_runtime, catalog, crm_source
):
    workflow = EngagementWorkflow(mock_runtime, FileArtifactStore(tmp_path))
    result = await workflow.start(
        engagement_id="meridian",
        run_id="coverage",
        catalog=_approved(catalog),
        source_bindings=[SourceBinding("S-001", crm_source)],
    )

    assert result.status == RunStatus.BLOCKED
    assert result.stage == EngagementStage.CATALOG_ACCEPTED
    assert "missing=['S-002', 'S-003']" in (result.error or "")


@pytest.mark.asyncio
async def test_completed_run_resumes_without_repeating_agents(
    tmp_path,
    mock_runtime,
    catalog,
    crm_source,
    custodian_source,
    reference_source,
):
    store = FileArtifactStore(tmp_path)
    first = EngagementWorkflow(mock_runtime, store)
    bindings = [
        SourceBinding("S-001", crm_source),
        SourceBinding("S-002", custodian_source),
        SourceBinding("S-003", reference_source),
    ]
    completed = await first.start(
        engagement_id="meridian",
        run_id="resume",
        catalog=_approved(catalog),
        source_bindings=bindings,
    )
    assert completed.status == RunStatus.COMPLETED

    # A fresh workflow instance proves state is loaded from disk. Agents are
    # deliberately unusable: completed resume must return before invoking them.
    resumed = await EngagementWorkflow(
        mock_runtime,
        store,
        profiler=None,
        modeller=None,
        mapper=None,
    ).resume(engagement_id="meridian", run_id="resume")

    assert resumed.status == RunStatus.COMPLETED
    assert resumed.completed_nodes == completed.completed_nodes
    assert resumed.artifacts == completed.artifacts


@pytest.mark.asyncio
async def test_blocked_source_gate_resumes_from_persisted_catalog(
    tmp_path,
    mock_runtime,
    catalog,
    crm_source,
    custodian_source,
    reference_source,
):
    store = FileArtifactStore(tmp_path)
    workflow = EngagementWorkflow(mock_runtime, store)
    blocked = await workflow.start(
        engagement_id="meridian",
        run_id="repair-bindings",
        catalog=_approved(catalog),
        source_bindings=[SourceBinding("S-001", crm_source)],
    )
    assert blocked.status == RunStatus.BLOCKED
    assert blocked.completed_nodes == ["catalog_approval_gate"]

    resumed = await EngagementWorkflow(mock_runtime, store).resume(
        engagement_id="meridian",
        run_id="repair-bindings",
        source_bindings=[
            SourceBinding("S-001", crm_source),
            SourceBinding("S-002", custodian_source),
            SourceBinding("S-003", reference_source),
        ],
    )

    assert resumed.status == RunStatus.COMPLETED
    assert resumed.completed_nodes.count("catalog_approval_gate") == 1
    assert resumed.stage == EngagementStage.BUILD_PLANNED


@pytest.mark.asyncio
async def test_agent_framework_runs_the_typed_engagement_graph(
    tmp_path, mock_runtime, catalog, crm_source, custodian_source, reference_source
):
    result = await run_engagement_workflow(
        EngagementWorkflow(mock_runtime, FileArtifactStore(tmp_path / "artifacts")),
        engagement_id="meridian",
        run_id="framework",
        catalog=_approved(catalog),
        source_bindings=[
            SourceBinding("S-001", crm_source),
            SourceBinding("S-002", custodian_source),
            SourceBinding("S-003", reference_source),
        ],
    )

    assert result.status == RunStatus.COMPLETED
    assert result.stage == EngagementStage.BUILD_PLANNED
    assert result.completed_nodes[-4:] == [
        "profile_sources",
        "build_logical_model",
        "create_mappings",
        "plan_build",
    ]


@pytest.mark.asyncio
async def test_agent_framework_file_checkpoint_resume_skips_profile_executor(
    tmp_path, mock_runtime, catalog, crm_source, custodian_source, reference_source
):
    artifacts = FileArtifactStore(tmp_path / "artifacts")
    storage = _checkpoint_store(tmp_path / "checkpoints")
    bindings = [
        SourceBinding("S-001", crm_source),
        SourceBinding("S-002", custodian_source),
        SourceBinding("S-003", reference_source),
    ]
    await run_engagement_workflow(
        EngagementWorkflow(mock_runtime, artifacts),
        engagement_id="meridian",
        run_id="framework-resume",
        catalog=_approved(catalog),
        source_bindings=bindings,
        checkpoint_storage=storage,
    )
    checkpoints = await storage.list_checkpoints(
        workflow_name="engagement-discovery-modelling-build-plan-v1"
    )
    after_profile = next(cp for cp in checkpoints if cp.iteration_count == 1)

    profiler = MagicMock()
    profiler.execute = AsyncMock(side_effect=AssertionError("profiling repeated"))
    resumed = await run_engagement_workflow(
        EngagementWorkflow(mock_runtime, artifacts, profiler=profiler),
        source_bindings=bindings,
        checkpoint_storage=_checkpoint_store(tmp_path / "checkpoints"),
        checkpoint_id=str(after_profile.checkpoint_id),
    )

    profiler.execute.assert_not_awaited()
    assert resumed.status == RunStatus.COMPLETED
    assert resumed.completed_nodes.count("profile_sources") == 1


@pytest.mark.asyncio
async def test_agent_framework_builds_each_table_and_persists_verified_receipts(
    tmp_path, mock_runtime, catalog, crm_source, custodian_source, reference_source
):
    store = FileArtifactStore(tmp_path / "artifacts")
    runner = _BuildRunner()
    result = await run_engagement_workflow(
        EngagementWorkflow(mock_runtime, store),
        engagement_id="meridian",
        run_id="table-builds",
        catalog=_approved(catalog),
        source_bindings=[
            SourceBinding("S-001", crm_source),
            SourceBinding("S-002", custodian_source),
            SourceBinding("S-003", reference_source),
        ],
        build_runner=runner,
    )

    receipts = store.get(result.artifacts["build_receipts"], BuildReceiptPackage)
    assert result.status == RunStatus.COMPLETED
    assert result.stage == EngagementStage.BUILT
    assert result.completed_nodes[-2:] == ["plan_build", "execute_build_plan"]
    assert len(runner.calls) == len(receipts.receipts)
    assert all(receipt.verified for receipt in receipts.receipts)
    assert all(call.idempotency_key.startswith("table-build:") for call in runner.calls)


@pytest.mark.asyncio
async def test_failed_table_blocks_and_resume_skips_verified_receipts(
    tmp_path, mock_runtime, catalog, crm_source, custodian_source, reference_source
):
    store = FileArtifactStore(tmp_path / "artifacts")
    workflow = EngagementWorkflow(mock_runtime, store)
    bindings = [
        SourceBinding("S-001", crm_source),
        SourceBinding("S-002", custodian_source),
        SourceBinding("S-003", reference_source),
    ]
    planned = await workflow.start(
        engagement_id="meridian",
        run_id="retry-build",
        catalog=_approved(catalog),
        source_bindings=bindings,
    )
    planned.status = RunStatus.RUNNING
    first_runner = _BuildRunner(fail_on_call=2)
    blocked = await workflow._execute_build_plan(planned, first_runner)

    assert blocked is not None
    assert blocked.status == RunStatus.BLOCKED
    assert blocked.stage == EngagementStage.BUILD_PLANNED
    assert "Fabric run failed" in (blocked.error or "")
    first_success_key = first_runner.calls[0].idempotency_key

    persisted = store.load_state("meridian", "retry-build", type(planned))
    persisted.status = RunStatus.RUNNING
    persisted.error = None
    retry_runner = _BuildRunner()
    outcome = await workflow._execute_build_plan(persisted, retry_runner)

    assert outcome is None
    assert persisted.stage == EngagementStage.BUILT
    retry_keys = {call.idempotency_key for call in retry_runner.calls}
    assert first_success_key not in retry_keys
    receipts = store.get(
        persisted.artifacts["build_receipts"], BuildReceiptPackage
    ).receipts
    assert len(receipts) == len(first_runner.calls) + len(retry_runner.calls)
    verified_keys = {
        receipt.idempotency_key for receipt in receipts if receipt.verified
    }
    plan = store.get(persisted.artifacts["build_plan"], BuildPlan)
    assert len(verified_keys) == len(plan.items)


@pytest.mark.asyncio
async def test_legacy_mapping_list_is_migrated_without_manual_artifact_copying(
    tmp_path, mock_runtime, catalog, crm_source, custodian_source, reference_source
):
    store = FileArtifactStore(tmp_path / "artifacts")
    workflow = EngagementWorkflow(mock_runtime, store)
    state = await workflow.start(
        engagement_id="meridian",
        run_id="mapping-migration",
        catalog=_approved(catalog),
        source_bindings=[
            SourceBinding("S-001", crm_source),
            SourceBinding("S-002", custodian_source),
            SourceBinding("S-003", reference_source),
        ],
    )
    package = store.get(state.artifacts.pop("mapping_package"), MappingSpecPackage)
    state.artifacts["mapping_specs"] = workflow._put(
        state,
        package.specs,
        list[MappingSpec],
        "legacy-mapping-specs",
        "test_fixture",
    )
    state.graph_version = "engagement-v1"
    state.stage = EngagementStage.MAPPED
    state.status = RunStatus.RUNNING

    workflow._plan_build(state)

    restored = store.get(state.artifacts["mapping_package"], MappingSpecPackage)
    assert restored == package
    assert state.graph_version == "engagement-v3"
    assert state.stage == EngagementStage.BUILD_PLANNED


@pytest.mark.asyncio
async def test_framework_approval_suspends_and_resumes_in_a_fresh_process(
    tmp_path, mock_runtime, catalog, crm_source, custodian_source, reference_source
):
    artifacts = FileArtifactStore(tmp_path / "artifacts")
    checkpoint_path = tmp_path / "checkpoints"
    bindings = [
        SourceBinding("S-001", crm_source),
        SourceBinding("S-002", custodian_source),
        SourceBinding("S-003", reference_source),
    ]
    policy = ApprovalPolicy(
        policy_id="production-build-v1",
        requested_role="data-platform-owner",
        scope="publish approved build plan to Fabric",
    )
    waiting_runner = _BuildRunner()
    waiting = await run_engagement_workflow(
        EngagementWorkflow(mock_runtime, artifacts),
        engagement_id="meridian",
        run_id="approval-resume",
        ticket_id="60431",
        catalog=_approved(catalog),
        source_bindings=bindings,
        checkpoint_storage=_checkpoint_store(checkpoint_path),
        build_runner=waiting_runner,
        approval_policy=policy,
    )

    assert waiting.status == RunStatus.WAITING_FOR_APPROVAL
    assert waiting.pending_approval_id
    assert waiting_runner.calls == []
    request = artifacts.get(waiting.artifacts["approval_request"], ApprovalRequest)
    assert request.artifact_hashes["build_plan"].startswith("sha256:")
    assert request.requested_role == "data-platform-owner"

    storage = _checkpoint_store(checkpoint_path)
    checkpoints = await storage.list_checkpoints(
        workflow_name="engagement-discovery-modelling-approved-build-v3"
    )
    suspended = max(checkpoints, key=lambda checkpoint: checkpoint.iteration_count)
    resumed_runner = _BuildRunner()
    completed = await run_engagement_workflow(
        EngagementWorkflow(mock_runtime, artifacts),
        source_bindings=bindings,
        checkpoint_storage=storage,
        checkpoint_id=str(suspended.checkpoint_id),
        build_runner=resumed_runner,
        approval_policy=policy,
        approval_response=ApprovalDecision(
            approval_id=request.approval_id,
            outcome=ApprovalOutcome.APPROVED,
            actor="owner@example.com",
            reason="Reviewed mapping package and build plan",
        ),
    )

    assert completed.status == RunStatus.COMPLETED
    assert completed.stage == EngagementStage.BUILT
    assert "approve_build" in completed.completed_nodes
    assert resumed_runner.calls
    decision = artifacts.get(
        completed.artifacts["approval_decision"], ApprovalDecision
    )
    assert decision.actor == "owner@example.com"


@pytest.mark.asyncio
async def test_rejected_and_expired_approvals_are_explicit_blocked_paths(
    tmp_path, mock_runtime, catalog, crm_source, custodian_source, reference_source
):
    artifacts = FileArtifactStore(tmp_path / "artifacts")
    workflow = EngagementWorkflow(mock_runtime, artifacts)
    state = await workflow.start(
        engagement_id="meridian",
        run_id="approval-outcomes",
        catalog=_approved(catalog),
        source_bindings=[
            SourceBinding("S-001", crm_source),
            SourceBinding("S-002", custodian_source),
            SourceBinding("S-003", reference_source),
        ],
    )
    request = workflow.request_build_approval(
        state,
        ApprovalPolicy(
            policy_id="production-build-v1",
            requested_role="owner",
            scope="Fabric build",
        ),
    )
    rejected = workflow.record_build_approval(
        state,
        ApprovalDecision(
            approval_id=request.approval_id,
            outcome=ApprovalOutcome.REJECTED,
            actor="owner@example.com",
            reason="Mapping requires correction",
        ),
    )
    assert rejected.status == RunStatus.BLOCKED
    assert "approval rejected" in (rejected.error or "")

    state.status = RunStatus.WAITING_FOR_APPROVAL
    state.error = None
    state.pending_approval_id = request.approval_id
    expired = workflow.record_build_approval(
        state,
        ApprovalDecision(
            approval_id=request.approval_id,
            outcome=ApprovalOutcome.APPROVED,
            actor="owner@example.com",
            decided_at=request.expires_at + timedelta(seconds=1),
            reason="Late approval",
        ),
    )
    assert expired.status == RunStatus.BLOCKED
    assert "approval expired" in (expired.error or "")
    expired_decision = artifacts.get(
        expired.artifacts["approval_decision"], ApprovalDecision
    )
    assert expired_decision.outcome == ApprovalOutcome.EXPIRED
    assert expired_decision.actor == "system"


@pytest.mark.asyncio
async def test_independent_tables_run_in_parallel_after_dependencies_finish(
    tmp_path, mock_runtime, catalog, crm_source, custodian_source, reference_source
):
    store = FileArtifactStore(tmp_path / "artifacts")
    runner = _ConcurrentBuildRunner()
    result = await run_engagement_workflow(
        EngagementWorkflow(mock_runtime, store),
        engagement_id="meridian",
        run_id="dependency-waves",
        catalog=_approved(catalog),
        source_bindings=[
            SourceBinding("S-001", crm_source),
            SourceBinding("S-002", custodian_source),
            SourceBinding("S-003", reference_source),
        ],
        build_runner=runner,
    )

    plan = store.get(result.artifacts["build_plan"], BuildPlan)
    positions = {
        event: index for index, event in enumerate(runner.events)
    }
    assert runner.max_active > 1
    for item in plan.items:
        for dependency in item.dependencies:
            assert positions[("finish", dependency)] < positions[("start", item.target_id)]


@pytest.mark.asyncio
async def test_failed_wave_prevents_downstream_table_execution(
    tmp_path, mock_runtime, catalog, crm_source, custodian_source, reference_source
):
    store = FileArtifactStore(tmp_path / "artifacts")
    workflow = EngagementWorkflow(mock_runtime, store)
    state = await workflow.start(
        engagement_id="meridian",
        run_id="failed-wave",
        catalog=_approved(catalog),
        source_bindings=[
            SourceBinding("S-001", crm_source),
            SourceBinding("S-002", custodian_source),
            SourceBinding("S-003", reference_source),
        ],
    )
    state.status = RunStatus.RUNNING
    runner = _BuildRunner(fail_on_call=1)
    blocked = await workflow._execute_build_plan(state, runner)
    plan = store.get(state.artifacts["build_plan"], BuildPlan)

    assert blocked is not None and blocked.status == RunStatus.BLOCKED
    assert {call.target_id for call in runner.calls} == set(plan.waves[0])
