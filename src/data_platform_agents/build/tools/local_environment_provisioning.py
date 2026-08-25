"""Durable local runner for the repository's vetted Fabric deployment scripts."""

from __future__ import annotations

import json
import os
import subprocess
import tempfile
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Protocol

from ...core.base_agent import AgentResult, AgentStatus


@dataclass(frozen=True)
class LocalEnvironmentSpec:
    platform_repo: Path
    workspaces: dict[str, str]
    sector_directory: str

    def __post_init__(self) -> None:
        root = Path(self.platform_repo).resolve()
        if not root.is_dir():
            raise ValueError(f"platform repository not found: {root}")
        required = {"bronze", "silver", "gold", "log", "reporting"}
        if missing := required - set(self.workspaces):
            raise ValueError(f"missing workspaces: {', '.join(sorted(missing))}")
        sector = (root / self.sector_directory).resolve()
        if root not in sector.parents or not sector.is_dir():
            raise ValueError("sector_directory must resolve inside platform_repo")


@dataclass
class LocalStageRecord:
    status: str = "pending"
    detail: str = ""


@dataclass
class LocalDeploymentRecord:
    stages: dict[str, LocalStageRecord] = field(default_factory=dict)


class LocalDeploymentStore:
    def __init__(self, path: str | Path):
        self.path = Path(path)

    def load(self) -> LocalDeploymentRecord:
        if not self.path.exists():
            return LocalDeploymentRecord()
        raw = json.loads(self.path.read_text(encoding="utf-8"))
        return LocalDeploymentRecord(
            stages={name: LocalStageRecord(**stage) for name, stage in raw["stages"].items()}
        )

    def save(self, record: LocalDeploymentRecord) -> None:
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


class CommandRunner(Protocol):
    def run(self, command: list[str], *, cwd: Path, env: dict[str, str]) -> None: ...


class SubprocessCommandRunner:
    def run(self, command: list[str], *, cwd: Path, env: dict[str, str]) -> None:
        subprocess.run(command, cwd=cwd, env=env, check=True)  # noqa: S603


class LocalScriptEnvironmentProvisioner:
    """Run one checkpointed deployment stage per call using local ``az login``."""

    scripts = Path("_shared/devops-pipelines/templates/scripts")

    def __init__(self, runner: CommandRunner | None = None):
        self.runner = runner or SubprocessCommandRunner()

    def _stages(self, spec: LocalEnvironmentSpec) -> list[tuple[str, str, str, tuple[str, ...]]]:
        ws = spec.workspaces
        stages: list[tuple[str, str, str, tuple[str, ...]]] = []
        for layer in ("bronze", "silver", "gold"):
            stages.append(
                (f"publish:{layer}", "publish-environments.sh",
                 "fabric_publish_environments_by_workspace_name", (ws[layer],))
            )
        for layer, lakehouse in (("bronze", "bronze"), ("silver", "silver"),
                                 ("gold", "gold"), ("log", "observability")):
            stages.append(
                (f"bind-notebooks:{layer}", "connect-notebooks.sh",
                 "fabric_connect_notebooks_to_lakehouse_api", (ws[layer], lakehouse))
            )
        stages.extend(
            [
                ("bind-models:gold", "connect-semantic-models.sh",
                 "fabric_connect_semantic_models_to_lakehouse", (ws["gold"], "gold")),
                ("bind-models:log", "connect-semantic-models.sh",
                 "fabric_connect_semantic_models_to_lakehouse", (ws["log"], "observability")),
                ("bind-models:reporting", "connect-semantic-models.sh",
                 "fabric_connect_semantic_models_to_lakehouse",
                 (ws["reporting"], "gold", ws["gold"])),
                ("shortcuts:silver", "update-shortcuts.sh",
                 "fabric_update_shortcuts_to_lakehouse",
                 (ws["silver"], "silver", ws["bronze"], "bronze")),
                ("shortcuts:gold", "update-shortcuts.sh",
                 "fabric_update_shortcuts_to_lakehouse",
                 (ws["gold"], "gold", ws["silver"], "silver")),
                ("shortcuts:log", "update-shortcuts.sh",
                 "fabric_update_shortcuts_to_lakehouse",
                 (ws["log"], "observability", ws["silver"], "silver", "silver_log")),
            ]
        )
        return stages

    def execute_next(
        self, spec: LocalEnvironmentSpec, store: LocalDeploymentStore
    ) -> AgentResult:
        root = Path(spec.platform_repo).resolve()
        record = store.load()
        for name, script_name, function, args in self._stages(spec):
            stage = record.stages.setdefault(name, LocalStageRecord())
            if stage.status == "ok":
                continue
            script = (root / self.scripts / script_name).resolve()
            if root not in script.parents or not script.is_file():
                raise ValueError(f"deployment script not found: {script}")
            command = [
                "bash",
                "-c",
                'source "$1"; shift; "$@"',
                "local-provisioner",
                str(script),
                function,
                *args,
            ]
            try:
                self.runner.run(
                    command,
                    cwd=root,
                    env={**os.environ, "Build_SourcesDirectory": str(root)},
                )
            except (subprocess.CalledProcessError, OSError) as exc:
                stage.status = "failed"
                stage.detail = f"{type(exc).__name__}: {exc}"
                store.save(record)
                return AgentResult(
                    agent_name="environment:local-deploy",
                    status=AgentStatus.FAILED,
                    error=stage.detail,
                    artifacts={"local_deployment": asdict(record)},
                )
            stage.status = "ok"
            store.save(record)
            return AgentResult(
                agent_name="environment:local-deploy",
                status=AgentStatus.RUNNING,
                output={"completed_stage": name},
                artifacts={"local_deployment": asdict(record)},
            )
        return AgentResult(
            agent_name="environment:local-deploy",
            status=AgentStatus.COMPLETED,
            output=asdict(record),
            artifacts={"local_deployment": asdict(record)},
        )
