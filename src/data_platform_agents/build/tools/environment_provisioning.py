"""Durable adapter over the platform repository's ADO deployment pipeline."""

from __future__ import annotations

import json
import os
import re
import tempfile
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from enum import StrEnum
from pathlib import Path
from typing import Any, Protocol

from ...core.base_agent import AgentResult, AgentStatus

_SUFFIX = re.compile(r"^[A-Za-z0-9][A-Za-z0-9-]{1,38}$")
DEFAULT_PIPELINE = "developer-workspace-deployment"


class DeploymentState(StrEnum):
    NOT_STARTED = "not_started"
    RUNNING = "running"
    SUCCEEDED = "succeeded"
    FAILED = "failed"
    CANCELED = "canceled"
    TIMED_OUT = "timed_out"


@dataclass(frozen=True)
class EnvironmentSpec:
    """Tenant-neutral intent passed to the existing deployment pipeline."""

    environment_id: str
    source_branch: str
    capacity_id: str | None = None
    layers: tuple[str, ...] = ("bronze", "silver", "gold", "log", "reporting")
    reuse_existing_workspaces: bool = False
    shortcut_source: str = "developer"
    deploy_apps: bool = False
    apps: tuple[str, ...] = ()
    apps_reporting_source: str = "developer"

    def __post_init__(self) -> None:
        if not _SUFFIX.fullmatch(self.environment_id):
            raise ValueError(
                "environment_id must be 2-39 letters, digits, or hyphens"
            )
        if not self.source_branch.strip():
            raise ValueError("source_branch is required")
        if not self.reuse_existing_workspaces and not self.capacity_id:
            raise ValueError("capacity_id is required when creating workspaces")
        allowed = {"bronze", "silver", "gold", "log", "reporting"}
        if not self.layers or len(self.layers) != len(set(self.layers)):
            raise ValueError("layers must be non-empty and unique")
        if unknown := set(self.layers) - allowed:
            raise ValueError(f"unsupported layers: {', '.join(sorted(unknown))}")
        if self.shortcut_source not in {"developer", "main"}:
            raise ValueError("shortcut_source must be developer or main")
        if self.apps_reporting_source not in {"developer", "main"}:
            raise ValueError("apps_reporting_source must be developer or main")
        if self.deploy_apps and not self.apps:
            raise ValueError("apps must be supplied when deploy_apps is enabled")

    @property
    def workspace_names(self) -> dict[str, str]:
        return {layer: f"temp-{layer}-{self.environment_id}" for layer in self.layers}

    def template_parameters(self) -> dict[str, Any]:
        selected = set(self.layers)
        parameters: dict[str, Any] = {
            "devSuffix": self.environment_id,
            "createBronze": "bronze" in selected,
            "createSilver": "silver" in selected,
            "createGold": "gold" in selected,
            "createLog": "log" in selected,
            "createReporting": "reporting" in selected,
            "createApps": self.deploy_apps,
            "appsReportingSource": self.apps_reporting_source,
            "shortcutSource": self.shortcut_source,
            "gitBranch": self.source_branch,
            "skipWorkspaceCreation": self.reuse_existing_workspaces,
        }
        if self.capacity_id:
            parameters["capacityId"] = self.capacity_id
        if self.deploy_apps:
            parameters["appsList"] = ",".join(self.apps)
        return parameters


@dataclass
class DeploymentRecord:
    environment_id: str
    source_branch: str
    pipeline_name: str
    state: DeploymentState = DeploymentState.NOT_STARTED
    run_id: int | None = None
    queued_at: str | None = None
    completed_at: str | None = None
    result: str | None = None
    run_url: str | None = None
    error: str | None = None


class DeploymentStore:
    """Atomic state persistence prevents duplicate pipeline runs on resume."""

    def __init__(self, path: str | Path):
        self.path = Path(path)

    def load(self) -> DeploymentRecord | None:
        if not self.path.exists():
            return None
        raw = json.loads(self.path.read_text(encoding="utf-8"))
        raw["state"] = DeploymentState(raw["state"])
        return DeploymentRecord(**raw)

    def save(self, record: DeploymentRecord) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        fd, temporary = tempfile.mkstemp(prefix=f".{self.path.name}.", dir=self.path.parent)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                json.dump(asdict(record), handle, indent=2, sort_keys=True)
                handle.write("\n")
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(temporary, self.path)
        finally:
            if os.path.exists(temporary):
                os.unlink(temporary)


class PipelineClient(Protocol):
    organization_url: str
    project: str

    def run_pipeline(
        self,
        pipeline_name: str,
        branch: str = "main",
        template_parameters: dict[str, Any] | None = None,
        variables: dict[str, Any] | None = None,
    ) -> int: ...

    def get_pipeline_run(self, pipeline_name: str, run_id: int) -> dict[str, Any]: ...


class AzureDevOpsEnvironmentProvisioner:
    """Queue once, then resume by polling the recorded ADO pipeline run."""

    def __init__(self, client: PipelineClient, pipeline_name: str = DEFAULT_PIPELINE):
        self.client = client
        self.pipeline_name = pipeline_name

    def start_or_resume(
        self, spec: EnvironmentSpec, store: DeploymentStore
    ) -> DeploymentRecord:
        record = store.load()
        if record is None:
            record = DeploymentRecord(
                environment_id=spec.environment_id,
                source_branch=spec.source_branch,
                pipeline_name=self.pipeline_name,
            )
        elif (
            record.environment_id != spec.environment_id
            or record.source_branch != spec.source_branch
            or record.pipeline_name != self.pipeline_name
        ):
            raise ValueError("deployment state belongs to a different environment")

        if record.state in {
            DeploymentState.SUCCEEDED,
            DeploymentState.FAILED,
            DeploymentState.CANCELED,
            DeploymentState.TIMED_OUT,
        }:
            return record
        if record.run_id is None:
            run_id = self.client.run_pipeline(
                self.pipeline_name,
                branch=spec.source_branch,
                template_parameters=spec.template_parameters(),
            )
            record.run_id = run_id
            record.state = DeploymentState.RUNNING
            record.queued_at = datetime.now(UTC).isoformat()
            base = self.client.organization_url.rstrip("/")
            record.run_url = f"{base}/{self.client.project}/_build/results?buildId={run_id}"
            store.save(record)
        return self.refresh(record, store)

    def refresh(
        self, record: DeploymentRecord, store: DeploymentStore
    ) -> DeploymentRecord:
        if record.run_id is None:
            raise ValueError("cannot refresh a deployment without a run ID")
        info = self.client.get_pipeline_run(record.pipeline_name, record.run_id)
        if info["state"] != "completed":
            record.state = DeploymentState.RUNNING
            store.save(record)
            return record

        result = str(info.get("result") or "failed").lower()
        record.result = result
        record.completed_at = datetime.now(UTC).isoformat()
        record.state = {
            "succeeded": DeploymentState.SUCCEEDED,
            "canceled": DeploymentState.CANCELED,
            "cancelled": DeploymentState.CANCELED,
        }.get(result, DeploymentState.FAILED)
        if record.state != DeploymentState.SUCCEEDED:
            record.error = f"deployment pipeline completed with result: {result}"
        store.save(record)
        return record


class EnvironmentProvisioningStage:
    """Workflow boundary that reuses the platform's existing result vocabulary."""

    name = "environment:deploy"

    def __init__(self, provisioner: AzureDevOpsEnvironmentProvisioner):
        self.provisioner = provisioner

    def execute(self, spec: EnvironmentSpec, store: DeploymentStore) -> AgentResult:
        record = self.provisioner.start_or_resume(spec, store)
        status = {
            DeploymentState.SUCCEEDED: AgentStatus.COMPLETED,
            DeploymentState.FAILED: AgentStatus.FAILED,
            DeploymentState.CANCELED: AgentStatus.FAILED,
            DeploymentState.TIMED_OUT: AgentStatus.FAILED,
        }.get(record.state, AgentStatus.RUNNING)
        return AgentResult(
            agent_name=self.name,
            status=status,
            output=asdict(record),
            error=record.error,
            artifacts={
                "environment_spec": asdict(spec),
                "workspace_names": spec.workspace_names,
                "deployment": asdict(record),
            },
        )
