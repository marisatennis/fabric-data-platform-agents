"""Discovery-to-modelling-to-build engagement graph (#60429/#60430).

The graph persists every suite boundary as a typed immutable artifact.  It
can stop at a build plan or invoke an injected per-table side-effect boundary.
Receipts make table-level restarts safe; durability within a table remains the
responsibility of the build runner until #60452 splits its internal activities.
"""

from __future__ import annotations

import asyncio
import uuid
from dataclasses import dataclass, field
from datetime import UTC, datetime
from enum import StrEnum
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from ..core.base_agent import AgentContext, BaseAgent
from ..discovery.schemas import RequirementsCatalog
from ..modelling.agents import Modeller, SourceProfiler, SourceToTargetMapper
from ..modelling.mapping import MappingFile
from ..modelling.profiling import SourceProfileReport
from ..modelling.profiling.connectors import SourceConnector
from ..modelling.schemas import LogicalModel
from ..modelling.schemas.mapping_spec import MappingSpec, MappingSpecPackage
from .approvals import ApprovalDecision, ApprovalOutcome, ApprovalPolicy, ApprovalRequest
from .artifacts import ArtifactRef, ArtifactStore
from .build_execution import (
    BuildReceipt,
    BuildReceiptPackage,
    BuildReceiptStatus,
    TableBuildRequest,
    TableBuildRunner,
)
from .dependency_dag import build_dependency_plan


class RunStatus(StrEnum):
    RUNNING = "running"
    WAITING_FOR_APPROVAL = "waiting_for_approval"
    BLOCKED = "blocked"
    COMPLETED = "completed"
    FAILED = "failed"
class EngagementStage(StrEnum):
    CREATED = "created"
    CATALOG_ACCEPTED = "catalog_accepted"
    SOURCES_PROFILED = "sources_profiled"
    MODELLED = "modelled"
    MAPPED = "mapped"
    BUILD_PLANNED = "build_planned"
    BUILT = "built"


class BuildPlanItem(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    target_id: str
    table_name: str
    layer: str
    mapping_spec_id: str
    dependencies: list[str] = Field(default_factory=list)


class BuildPlan(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    plan_version: Literal["2.0"] = "2.0"
    items: list[BuildPlanItem] = Field(min_length=1)
    waves: list[list[str]] = Field(default_factory=list)


class EngagementRunState(BaseModel):
    """Durable routing state; large values live behind artifact references."""

    model_config = ConfigDict(extra="forbid")

    engagement_id: str
    run_id: str
    ticket_id: str | None = None
    graph_version: str = "engagement-v3"
    status: RunStatus = RunStatus.RUNNING
    stage: EngagementStage = EngagementStage.CREATED
    artifacts: dict[str, ArtifactRef] = Field(default_factory=dict)
    completed_nodes: list[str] = Field(default_factory=list)
    pending_approval_id: str | None = None
    error: str | None = None
    created_at: datetime = Field(default_factory=lambda: datetime.now(UTC))
    updated_at: datetime = Field(default_factory=lambda: datetime.now(UTC))


@dataclass(frozen=True)
class SourceBinding:
    """Runtime-only binding from an approved catalogue source to a connector."""

    source_id: str
    connector: SourceConnector
    foreign_key_hints: list[Any] = field(default_factory=list)


class EngagementWorkflow:
    """Persisted engagement graph over the existing modelling suite agents."""

    def __init__(
        self,
        runtime: Any,
        store: ArtifactStore,
        *,
        profiler: BaseAgent | None = None,
        modeller: BaseAgent | None = None,
        mapper: BaseAgent | None = None,
    ) -> None:
        self.runtime = runtime
        self.store = store
        self.profiler = profiler or SourceProfiler(runtime)
        self.modeller = modeller or Modeller(runtime)
        self.mapper = mapper or SourceToTargetMapper(runtime)

    async def start(
        self,
        *,
        engagement_id: str,
        catalog: RequirementsCatalog,
        source_bindings: list[SourceBinding],
        run_id: str | None = None,
        ticket_id: str | None = None,
        metadata: dict[str, Any] | None = None,
    ) -> EngagementRunState:
        state = self.prepare(
            engagement_id=engagement_id,
            catalog=catalog,
            run_id=run_id,
            ticket_id=ticket_id,
        )
        if state.status == RunStatus.BLOCKED:
            return state
        return await self._continue(state, source_bindings, metadata or {})

    def prepare(
        self,
        *,
        engagement_id: str,
        catalog: RequirementsCatalog,
        run_id: str | None = None,
        ticket_id: str | None = None,
    ) -> EngagementRunState:
        """Persist the approved graph input without executing downstream nodes."""
        state = EngagementRunState(
            engagement_id=engagement_id,
            run_id=run_id or uuid.uuid4().hex,
            ticket_id=ticket_id,
        )
        if catalog.frontmatter.status != "approved":
            return self._block(
                state,
                "catalog_approval_gate",
                "catalog must be approved before modelling",
            )
        catalog_ref = self._put(
            state, catalog, RequirementsCatalog, "requirements-catalog", "catalog_approval_gate"
        )
        state.artifacts["catalog"] = catalog_ref
        self._complete(state, "catalog_approval_gate", EngagementStage.CATALOG_ACCEPTED)
        return state

    async def resume(
        self,
        *,
        engagement_id: str,
        run_id: str,
        source_bindings: list[SourceBinding] | None = None,
        metadata: dict[str, Any] | None = None,
    ) -> EngagementRunState:
        state = self.store.load_state(engagement_id, run_id, EngagementRunState)
        if state.status == RunStatus.COMPLETED:
            return state
        if state.status == RunStatus.BLOCKED:
            state.status = RunStatus.RUNNING
            state.error = None
        return await self._continue(state, source_bindings or [], metadata or {})

    async def _continue(
        self,
        state: EngagementRunState,
        bindings: list[SourceBinding],
        metadata: dict[str, Any],
    ) -> EngagementRunState:
        try:
            if state.stage == EngagementStage.CATALOG_ACCEPTED:
                result = await self._profile(state, bindings, metadata)
                if result is not None:
                    return result
            if state.stage == EngagementStage.SOURCES_PROFILED:
                result = await self._model(state, metadata)
                if result is not None:
                    return result
            if state.stage == EngagementStage.MODELLED:
                result = await self._map(state, metadata)
                if result is not None:
                    return result
            if state.stage == EngagementStage.MAPPED:
                self._plan_build(state)
            state.status = RunStatus.COMPLETED
            self.store.save_state(state)
            return state
        except Exception as exc:  # workflow boundary: persist the terminal truth
            state.status = RunStatus.FAILED
            state.error = f"{type(exc).__name__}: {exc}"
            state.updated_at = datetime.now(UTC)
            self.store.save_state(state)
            return state

    async def _profile(
        self,
        state: EngagementRunState,
        bindings: list[SourceBinding],
        metadata: dict[str, Any],
    ) -> EngagementRunState | None:
        catalog = self._get(state, "catalog", RequirementsCatalog)
        required = {source.id for source in catalog.sources}
        supplied = {binding.source_id for binding in bindings}
        if required != supplied:
            return self._block(
                state,
                "source_coverage_gate",
                f"source bindings must exactly cover catalog sources; "
                f"missing={sorted(required - supplied)}, extra={sorted(supplied - required)}",
            )
        profiles: list[SourceProfileReport] = []
        connectors = {binding.connector.system_name: binding.connector for binding in bindings}
        current_catalog = catalog
        for binding in bindings:
            result = await self.profiler.execute(
                f"Profile source {binding.source_id}",
                AgentContext(
                    workflow_id=state.run_id,
                    artifacts={
                        "catalog": current_catalog,
                        "source_id": binding.source_id,
                        "connector": binding.connector,
                        "foreign_key_hints": binding.foreign_key_hints,
                        "related_connectors": connectors,
                    },
                    metadata=metadata,
                ),
            )
            if not result.success:
                return self._block(state, "profile_sources", result.error or "profiling failed")
            current_catalog = result.artifacts["catalog"]
            profiles.append(result.artifacts["profile_report"])
        if not profiles:
            return self._block(state, "profile_sources", "profiling produced no profiles")
        state.artifacts["catalog"] = self._put(
            state, current_catalog, RequirementsCatalog, "profiled-catalog", "profile_sources"
        )
        state.artifacts["profiles"] = self._put(
            state, profiles, list[SourceProfileReport], "source-profiles", "profile_sources"
        )
        self._complete(state, "profile_sources", EngagementStage.SOURCES_PROFILED)
        return None

    async def _model(
        self, state: EngagementRunState, metadata: dict[str, Any]
    ) -> EngagementRunState | None:
        catalog = self._get(state, "catalog", RequirementsCatalog)
        profiles = self._get(state, "profiles", list[SourceProfileReport])
        result = await self.modeller.execute(
            "Build the logical model",
            AgentContext(
                workflow_id=state.run_id,
                artifacts={"catalog": catalog, "profiles": profiles},
                metadata=metadata,
            ),
        )
        if not result.success:
            return self._block(state, "build_logical_model", result.error or "modelling failed")
        model = result.artifacts.get("logical_model")
        if not isinstance(model, LogicalModel) or not model.entities:
            return self._block(state, "build_logical_model", "modelling produced no entities")
        state.artifacts["logical_model"] = self._put(
            state, model, LogicalModel, "logical-model", "build_logical_model"
        )
        self._complete(state, "build_logical_model", EngagementStage.MODELLED)
        return None

    async def _map(
        self, state: EngagementRunState, metadata: dict[str, Any]
    ) -> EngagementRunState | None:
        catalog = self._get(state, "catalog", RequirementsCatalog)
        profiles = self._get(state, "profiles", list[SourceProfileReport])
        model = self._get(state, "logical_model", LogicalModel)
        result = await self.mapper.execute(
            "Create typed source-to-target mappings",
            AgentContext(
                workflow_id=state.run_id,
                artifacts={
                    "catalog": catalog,
                    "profiles": profiles,
                    "logical_model": model,
                },
                metadata=metadata,
            ),
        )
        if not result.success:
            return self._block(state, "create_mappings", result.error or "mapping failed")
        package = result.artifacts.get("mapping_package")
        files = result.artifacts.get("mapping_files") or []
        if not isinstance(package, MappingSpecPackage) or not files:
            return self._block(state, "create_mappings", "mapper produced no buildable mappings")
        state.artifacts["mapping_package"] = self._put(
            state, package, MappingSpecPackage, "mapping-spec-package", "create_mappings"
        )
        state.artifacts["mapping_files"] = self._put(
            state, files, list[MappingFile], "mapping-documents", "create_mappings"
        )
        self._complete(state, "create_mappings", EngagementStage.MAPPED)
        return None

    def _plan_build(self, state: EngagementRunState) -> None:
        package = self._mapping_package(state)
        dependency_plan = build_dependency_plan(package)
        spec_ref = state.artifacts["mapping_package"]
        plan = BuildPlan(
            items=[
                BuildPlanItem(
                    target_id=spec.target_id,
                    table_name=spec.target_id.rsplit(".", 1)[-1],
                    layer=spec.layer,
                    mapping_spec_id=f"{spec_ref.artifact_id}#{index}",
                    dependencies=dependency_plan.dependencies[spec.target_id],
                )
                for index, spec in enumerate(package.specs)
            ],
            waves=dependency_plan.waves,
        )
        state.artifacts["build_plan"] = self._put(
            state, plan, BuildPlan, "build-plan", "plan_build"
        )
        self._complete(state, "plan_build", EngagementStage.BUILD_PLANNED)

    async def _execute_build_plan(
        self,
        state: EngagementRunState,
        runner: TableBuildRunner,
        *,
        max_concurrency: int = 4,
    ) -> EngagementRunState | None:
        """Run the runtime dependency DAG as bounded topological waves.

        This is deliberately one deterministic framework activity rather than a
        fixed ``WorkflowBuilder`` fan-out.  The node set is data: it is derived
        from the immutable MappingSpec package only after the parent graph has
        started.  Every external table run has its own idempotency key and
        durable receipt, and no downstream wave starts until all receipts for
        the current wave are verified.  #60452 will replace each runner call
        with a durable child workflow for the table-internal lifecycle.
        """
        if max_concurrency < 1:
            raise ValueError("max_concurrency must be positive")
        plan = self._get(state, "build_plan", BuildPlan)
        mapping_package = self._mapping_package(state)
        receipt_package = (
            self._get(state, "build_receipts", BuildReceiptPackage)
            if "build_receipts" in state.artifacts
            else BuildReceiptPackage()
        )
        receipts = list(receipt_package.receipts)
        verified = {
            receipt.idempotency_key
            for receipt in receipts
            if receipt.status == BuildReceiptStatus.SUCCEEDED and receipt.verified
        }
        items = {item.target_id: item for item in plan.items}
        specs = {spec.target_id: spec for spec in mapping_package.specs}
        semaphore = asyncio.Semaphore(max_concurrency)

        async def execute(request: TableBuildRequest):
            async with semaphore:
                try:
                    result = await runner.execute(request)
                    return request, result, result.detail
                except Exception as exc:  # external boundary becomes persisted truth
                    return request, None, f"{type(exc).__name__}: {exc}"

        waves = plan.waves or build_dependency_plan(mapping_package).waves
        for wave in waves:
            requests = [
                TableBuildRequest.create(
                    engagement_id=state.engagement_id,
                    run_id=state.run_id,
                    target_id=target,
                    table_name=items[target].table_name,
                    layer=items[target].layer,
                    mapping_spec_id=items[target].mapping_spec_id,
                    mapping_spec=specs[target],
                )
                for target in wave
            ]
            pending = [
                request for request in requests if request.idempotency_key not in verified
            ]
            outcomes = await asyncio.gather(*(execute(request) for request in pending))
            failures: list[str] = []
            for request, result, detail in outcomes:
                succeeded = bool(result and result.succeeded)
                receipt = BuildReceipt(
                    idempotency_key=request.idempotency_key,
                    target_id=request.target_id,
                    mapping_spec_id=request.mapping_spec_id,
                    status=(
                        BuildReceiptStatus.SUCCEEDED
                        if succeeded
                        else BuildReceiptStatus.FAILED
                    ),
                    verified=bool(result and result.verified),
                    external_run_id=result.external_run_id if result else None,
                    detail=detail,
                    evidence=result.evidence if result else {},
                )
                receipts.append(receipt)
                state.artifacts["build_receipts"] = self._put(
                    state,
                    BuildReceiptPackage(receipts=receipts),
                    BuildReceiptPackage,
                    "build-receipts",
                    "execute_build_plan",
                )
                self.store.save_state(state)
                if succeeded and receipt.verified:
                    verified.add(receipt.idempotency_key)
                else:
                    failures.append(
                        f"{request.target_id}: "
                        + (detail or "adapter reported success without verification evidence")
                    )
            if failures:
                return self._block(
                    state, "execute_build_plan", "; ".join(sorted(failures))
                )
        self._complete(state, "execute_build_plan", EngagementStage.BUILT)
        return None

    def _mapping_package(self, state: EngagementRunState) -> MappingSpecPackage:
        """Load the canonical package, migrating pre-#60449 list artifacts once."""
        if "mapping_package" in state.artifacts:
            return self._get(state, "mapping_package", MappingSpecPackage)
        legacy_ref = state.artifacts.get("mapping_specs")
        if legacy_ref is None:
            raise RuntimeError("run has no canonical mapping package")
        package = MappingSpecPackage(specs=self.store.get(legacy_ref, list[MappingSpec]))
        state.artifacts["mapping_package"] = self._put(
            state,
            package,
            MappingSpecPackage,
            "mapping-spec-package",
            "migrate_mapping_package",
        )
        state.graph_version = "engagement-v3"
        self.store.save_state(state)
        return package

    def request_build_approval(
        self, state: EngagementRunState, policy: ApprovalPolicy
    ) -> ApprovalRequest:
        request = ApprovalRequest.create(
            policy=policy,
            engagement_id=state.engagement_id,
            run_id=state.run_id,
            node_id="approve_build",
            artifact_hashes={
                key: ref.content_hash
                for key, ref in state.artifacts.items()
                if not key.startswith("approval_")
            },
        )
        state.artifacts["approval_request"] = self._put(
            state,
            request,
            ApprovalRequest,
            "approval-request",
            "approve_build",
        )
        state.pending_approval_id = request.approval_id
        state.status = RunStatus.WAITING_FOR_APPROVAL
        state.error = None
        state.updated_at = datetime.now(UTC)
        self.store.save_state(state)
        return request

    def record_build_approval(
        self, state: EngagementRunState, decision: ApprovalDecision
    ) -> EngagementRunState:
        request = self._get(state, "approval_request", ApprovalRequest)
        if decision.approval_id != request.approval_id:
            return self._block(state, "approve_build", "approval ID does not match request")
        outcome = decision.outcome
        if decision.decided_at > request.expires_at:
            outcome = ApprovalOutcome.EXPIRED
            decision = decision.model_copy(
                update={
                    "outcome": outcome,
                    "actor": "system",
                    "reason": "approval response arrived after expiry",
                }
            )
        state.artifacts["approval_decision"] = self._put(
            state,
            decision,
            ApprovalDecision,
            "approval-decision",
            "approve_build",
        )
        state.pending_approval_id = None
        if outcome == ApprovalOutcome.APPROVED:
            state.status = RunStatus.RUNNING
            state.error = None
            if "approve_build" not in state.completed_nodes:
                state.completed_nodes.append("approve_build")
            state.updated_at = datetime.now(UTC)
            self.store.save_state(state)
            return state
        detail = "approval rejected" if outcome == ApprovalOutcome.REJECTED else "approval expired"
        return self._block(state, "approve_build", f"{detail}: {decision.reason}")

    def _put(
        self,
        state: EngagementRunState,
        value: Any,
        type_hint: Any,
        artifact_type: str,
        producer: str,
    ) -> ArtifactRef:
        return self.store.put(
            value,
            type_hint,
            artifact_type=artifact_type,
            engagement_id=state.engagement_id,
            run_id=state.run_id,
            producer_node=producer,
            ticket_id=state.ticket_id,
        )

    def _get(self, state: EngagementRunState, key: str, type_hint: Any) -> Any:
        return self.store.get(state.artifacts[key], type_hint)

    def _complete(
        self, state: EngagementRunState, node: str, stage: EngagementStage
    ) -> None:
        if node not in state.completed_nodes:
            state.completed_nodes.append(node)
        state.stage = stage
        state.updated_at = datetime.now(UTC)
        self.store.save_state(state)

    def _block(
        self, state: EngagementRunState, node: str, detail: str
    ) -> EngagementRunState:
        state.status = RunStatus.BLOCKED
        state.error = f"{node}: {detail}"
        state.updated_at = datetime.now(UTC)
        self.store.save_state(state)
        return state
