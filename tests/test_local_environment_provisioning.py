from pathlib import Path
from unittest.mock import MagicMock

from data_platform_agents.build.tools.local_environment_provisioning import (
    LocalDeploymentStore,
    LocalEnvironmentSpec,
    LocalScriptEnvironmentProvisioner,
)


def spec(tmp_path: Path) -> LocalEnvironmentSpec:
    scripts = tmp_path / "_shared/devops-pipelines/templates/scripts"
    scripts.mkdir(parents=True)
    for name in (
        "publish-environments.sh", "connect-notebooks.sh",
        "connect-semantic-models.sh", "update-shortcuts.sh",
    ):
        (scripts / name).write_text("true\n")
    (tmp_path / "retail").mkdir()
    return LocalEnvironmentSpec(
        platform_repo=tmp_path,
        sector_directory="retail",
        workspaces={
            layer: f"ws-{layer}"
            for layer in ("bronze", "silver", "gold", "log", "reporting")
        },
    )


def test_local_stages_checkpoint_and_resume_without_repeating(tmp_path):
    runner = MagicMock()
    provisioner = LocalScriptEnvironmentProvisioner(runner)
    store = LocalDeploymentStore(tmp_path / "state.json")
    environment = spec(tmp_path)

    first = provisioner.execute_next(environment, store)
    second = provisioner.execute_next(environment, store)

    assert first.output["completed_stage"] == "publish:bronze"
    assert second.output["completed_stage"] == "publish:silver"
    assert runner.run.call_count == 2


def test_local_failure_is_typed_and_retries_same_stage(tmp_path):
    import subprocess

    runner = MagicMock()
    runner.run.side_effect = [subprocess.CalledProcessError(1, ["bash"]), None]
    provisioner = LocalScriptEnvironmentProvisioner(runner)
    store = LocalDeploymentStore(tmp_path / "state.json")
    environment = spec(tmp_path)

    failed = provisioner.execute_next(environment, store)
    retried = provisioner.execute_next(environment, store)

    assert not failed.success
    assert retried.output["completed_stage"] == "publish:bronze"
