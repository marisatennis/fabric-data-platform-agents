"""A resumable, linear-with-gates engagement orchestrator.

The first cut is intentionally linear.  The stage boundaries are durable and
named, so a later DAG executor can schedule the same steps without changing the
run-store contract.
"""

from __future__ import annotations

import inspect
import json
import os
import tempfile
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import asdict, dataclass, field, is_dataclass
from datetime import UTC, datetime
from enum import Enum, StrEnum
from pathlib import Path
from typing import Any

from pydantic import BaseModel

from ..build.tools.failure_classifier import classify_build_failure
from ..core.base_agent import AgentResult, AgentStatus
from ..discovery.workflows import IntakeRunSummary

RUN_STORE_VERSION = 1


class GateStatus(StrEnum):
    OK = "ok"
    FAILED = "failed"
    NEEDS_HUMAN = "needs_human"


@dataclass(frozen=True)
class GateVerdict:
    """Typed quality decision; a gate can never collapse to a bare boolean."""

    status: GateStatus
    reasons: tuple[str, ...] = ()

    @classmethod
    def ok(cls) -> GateVerdict:
        return cls(GateStatus.OK)

    @classmethod
    def failed(cls, *reasons: str) -> GateVerdict:
        return cls(GateStatus.FAILED, tuple(reasons))

    @classmethod
    def needs_human(cls, *reasons: str) -> GateVerdict:
        return cls(GateStatus.NEEDS_HUMAN, tuple(reasons))


class RunStatus(StrEnum):
    RUNNING = "running"
    PAUSED = "paused"
    FAILED = "failed"
    COMPLETED = "completed"


@dataclass
class StepState:
    """Persisted execution state, not a competing agent/stage result type."""

    status: str = "pending"
    attempts: int = 0
    output: Any = None
    artifacts: dict[str, Any] = field(default_factory=dict)
    verdict: GateVerdict | None = None
    error: str | None = None
    failure_classification: dict[str, Any] | None = None


@dataclass
class RunState:
    run_id: str
    status: RunStatus = RunStatus.RUNNING
    store_version: int = RUN_STORE_VERSION
    steps: dict[str, StepState] = field(default_factory=dict)
    approvals: list[dict[str, str]] = field(default_factory=list)


RunnerResult = AgentResult | IntakeRunSummary
Runner = Callable[[dict[str, Any]], RunnerResult | Awaitable[RunnerResult]]
Gate = Callable[[dict[str, Any]], GateVerdict | Awaitable[GateVerdict]]


@dataclass(frozen=True)
class StepSpec:
    name: str
    runner: Runner | None = None
    gate: Gate | None = None
    max_transient_retries: int = 2

    def __post_init__(self) -> None:
        if (self.runner is None) == (self.gate is None):
            raise ValueError("a step must define exactly one runner or gate")


class JsonRunStore:
    """Versioned, inspectable JSON files, one per engagement run.

    A same-directory temporary file plus ``os.replace`` prevents a process
    interruption from leaving a half-written checkpoint.
    """

    def __init__(self, root: str | Path):
        self.root = Path(root)

    def path_for(self, run_id: str) -> Path:
        if not run_id or Path(run_id).name != run_id:
            raise ValueError("run_id must be a non-empty filename-safe value")
        return self.root / f"{run_id}.json"

    def load(self, run_id: str) -> RunState | None:
        path = self.path_for(run_id)
        if not path.exists():
            return None
        data = json.loads(path.read_text(encoding="utf-8"))
        if data.get("store_version") != RUN_STORE_VERSION:
            raise ValueError(f"unsupported run-store version: {data.get('store_version')}")
        steps = {}
        for name, raw in data.get("steps", {}).items():
            verdict = raw.get("verdict")
            raw["verdict"] = (
                GateVerdict(GateStatus(verdict["status"]), tuple(verdict.get("reasons", [])))
                if verdict
                else None
            )
            steps[name] = StepState(**raw)
        return RunState(
            run_id=data["run_id"],
            status=RunStatus(data["status"]),
            store_version=data["store_version"],
            steps=steps,
            approvals=data.get("approvals", []),
        )

    def save(self, state: RunState) -> None:
        self.root.mkdir(parents=True, exist_ok=True)
        target = self.path_for(state.run_id)
        payload = _jsonable(state)
        fd, temporary = tempfile.mkstemp(prefix=f".{state.run_id}.", dir=self.root)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                json.dump(payload, handle, indent=2, sort_keys=True)
                handle.write("\n")
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(temporary, target)
        finally:
            if os.path.exists(temporary):
                os.unlink(temporary)

    def approve(self, run_id: str, actor: str) -> RunState:
        if not actor.strip():
            raise ValueError("approval actor must be identified")
        state = self.load(run_id)
        if state is None:
            raise KeyError(f"unknown run: {run_id}")
        state.approvals.append({"actor": actor, "at": datetime.now(UTC).isoformat()})
        self.save(state)
        return state


class EngagementOrchestrator:
    """Execute named stages, checkpointing after every attempt and verdict."""

    APPROVAL_STEP = "approval:discovery-to-modelling"

    @classmethod
    def for_single_table(
        cls,
        *,
        store: JsonRunStore,
        discovery: Runner,
        modelling: Runner,
        build_table: Runner,
        require_approval: bool = True,
    ) -> EngagementOrchestrator:
        """Compose the honest first-cut discovery → modelling → one-table build."""

        return cls(
            store=store,
            require_approval=require_approval,
            steps=[
                StepSpec("discovery", runner=discovery),
                StepSpec(cls.APPROVAL_STEP, gate=lambda _: GateVerdict.needs_human()),
                StepSpec("modelling", runner=modelling),
                StepSpec("gate:modelling", gate=modelling_metric_gate),
                StepSpec("build:table", runner=build_table),
            ],
        )

    def __init__(
        self,
        *,
        store: JsonRunStore,
        steps: list[StepSpec],
        require_approval: bool = True,
    ) -> None:
        names = [step.name for step in steps]
        if len(names) != len(set(names)):
            raise ValueError("step names must be unique")
        self.store = store
        self.steps = steps
        self.require_approval = require_approval

    async def run(self, run_id: str) -> RunState:
        state = self.store.load(run_id) or RunState(run_id=run_id)
        state.status = RunStatus.RUNNING
        self._checkpoint(state)

        context = self._rehydrate_context(state)
        for spec in self.steps:
            prior = state.steps.get(spec.name)
            if prior and prior.status == "ok":
                continue

            if spec.name == self.APPROVAL_STEP:
                verdict = self._approval_verdict(state)
                self._record_verdict(state, spec.name, verdict)
                if verdict.status is GateStatus.NEEDS_HUMAN:
                    state.status = RunStatus.PAUSED
                    self._checkpoint(state)
                    return state
                continue

            if spec.gate is not None:
                verdict = await _await_if_needed(spec.gate(context))
                if not isinstance(verdict, GateVerdict):
                    raise TypeError(f"gate {spec.name!r} must return GateVerdict")
                self._record_verdict(state, spec.name, verdict)
                if verdict.status is not GateStatus.OK:
                    state.status = (
                        RunStatus.PAUSED
                        if verdict.status is GateStatus.NEEDS_HUMAN
                        else RunStatus.FAILED
                    )
                    self._checkpoint(state)
                    return state
                continue

            finished = await self._run_step(spec, state, context)
            if not finished:
                state.status = RunStatus.FAILED
                self._checkpoint(state)
                return state

        state.status = RunStatus.COMPLETED
        self._checkpoint(state)
        return state

    async def _run_step(self, spec: StepSpec, state: RunState, context: dict[str, Any]) -> bool:
        assert spec.runner is not None
        step = state.steps.setdefault(spec.name, StepState())
        while True:
            step.attempts += 1
            step.status = "running"
            self._checkpoint(state)
            try:
                result = await _await_if_needed(spec.runner(context))
            except (ConnectionError, TimeoutError, RuntimeError, ValueError) as exc:
                result = AgentResult(
                    agent_name=spec.name,
                    status=AgentStatus.FAILED,
                    error=f"{type(exc).__name__}: {exc}",
                )

            ok, output, artifacts, error = _unpack_result(result)
            step.output = output
            step.artifacts = artifacts
            step.error = error
            context[spec.name] = output
            context.update(artifacts)
            if ok:
                step.status = "ok"
                step.failure_classification = None
                self._checkpoint(state)
                return True

            classification = classify_build_failure(error)
            step.status = "failed"
            step.failure_classification = classification.to_dict()
            self._checkpoint(state)
            retries_used = step.attempts - 1
            if not classification.retryable or retries_used >= spec.max_transient_retries:
                return False

    def _approval_verdict(self, state: RunState) -> GateVerdict:
        if not self.require_approval:
            return GateVerdict.ok()
        if state.approvals:
            return GateVerdict.ok()
        return GateVerdict.needs_human("discovery output requires explicit approval")

    def _record_verdict(self, state: RunState, name: str, verdict: GateVerdict) -> None:
        state.steps[name] = StepState(status=verdict.status.value, verdict=verdict)
        self._checkpoint(state)

    def _checkpoint(self, state: RunState) -> None:
        self.store.save(state)

    @staticmethod
    def _rehydrate_context(state: RunState) -> dict[str, Any]:
        context: dict[str, Any] = {}
        for name, step in state.steps.items():
            if step.status == "ok":
                context[name] = step.output
                context.update(step.artifacts)
        return context


def modelling_metric_gate(context: Mapping[str, Any]) -> GateVerdict:
    """Require every catalogue-level metric to be assigned to a fact."""

    catalogue = context.get("augmented_catalogue") or context.get("catalogue")
    if catalogue is None:
        return GateVerdict.failed("augmented catalogue artifact is missing")
    if isinstance(catalogue, BaseModel):
        catalogue = catalogue.model_dump(mode="json")
    expected = {metric["id"] for metric in catalogue.get("metrics", [])}
    mapped = {
        metric["id"] for fact in catalogue.get("facts", []) for metric in fact.get("metrics", [])
    }
    missing = sorted(expected - mapped)
    if missing:
        return GateVerdict.failed("catalogue metrics not mapped to a fact: " + ", ".join(missing))
    return GateVerdict.ok()


def _unpack_result(
    result: AgentResult | IntakeRunSummary,
) -> tuple[bool, Any, dict[str, Any], str | None]:
    if isinstance(result, AgentResult):
        return result.success, result.output, result.artifacts, result.error
    if isinstance(result, IntakeRunSummary):
        return result.ok, result.model_dump(mode="json"), {}, result.error
    raise TypeError("stage runner must return AgentResult or IntakeRunSummary")


async def _await_if_needed(value: Any) -> Any:
    return await value if inspect.isawaitable(value) else value


def _jsonable(value: Any) -> Any:
    if isinstance(value, BaseModel):
        return value.model_dump(mode="json")
    if is_dataclass(value):
        return {key: _jsonable(item) for key, item in asdict(value).items()}
    if isinstance(value, Enum):
        return value.value
    if isinstance(value, Mapping):
        return {str(key): _jsonable(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_jsonable(item) for item in value]
    if isinstance(value, datetime):
        return value.isoformat()
    return value
