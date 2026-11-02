from __future__ import annotations

from unittest.mock import MagicMock

import pytest

from data_platform_agents.build.tools.environment_provisioning import (
    AzureDevOpsEnvironmentProvisioner,
    DeploymentState,
    DeploymentStore,
    EnvironmentProvisioningStage,
    EnvironmentSpec,
)


def client() -> MagicMock:
    value = MagicMock()
    value.organization_url = "https://dev.azure.com/example"
    value.project = "platform"
    value.run_pipeline.return_value = 42
    value.get_pipeline_run.return_value = {
        "id": 42,
        "state": "inProgress",
        "result": None,
    }
    return value


def test_spec_maps_to_existing_developer_pipeline_contract():
    spec = EnvironmentSpec(
        "kingsway-e2e", "test/kingsway", capacity_id="capacity-1", layers=("bronze", "gold")
    )

    assert spec.workspace_names == {
        "bronze": "temp-bronze-kingsway-e2e",
        "gold": "temp-gold-kingsway-e2e",
    }
    assert spec.template_parameters()["createBronze"] is True
    assert spec.template_parameters()["createSilver"] is False
    assert spec.template_parameters()["gitBranch"] == "test/kingsway"
    assert "appsList" not in spec.template_parameters()


def test_resume_polls_recorded_run_without_queueing_again(tmp_path):
    ado = client()
    store = DeploymentStore(tmp_path / "deployment.json")
    provisioner = AzureDevOpsEnvironmentProvisioner(ado)
    spec = EnvironmentSpec("kingsway-e2e", "test/kingsway", capacity_id="capacity-1")

    first = provisioner.start_or_resume(spec, store)
    second = provisioner.start_or_resume(spec, store)

    assert first.run_id == second.run_id == 42
    ado.run_pipeline.assert_called_once()
    assert ado.get_pipeline_run.call_count == 2


def test_completed_failure_is_durable_and_not_requeued(tmp_path):
    ado = client()
    ado.get_pipeline_run.return_value = {
        "id": 42,
        "state": "completed",
        "result": "failed",
    }
    store = DeploymentStore(tmp_path / "deployment.json")
    provisioner = AzureDevOpsEnvironmentProvisioner(ado)
    spec = EnvironmentSpec("kingsway-e2e", "test/kingsway", capacity_id="capacity-1")

    failed = provisioner.start_or_resume(spec, store)
    resumed = provisioner.start_or_resume(spec, store)

    assert failed.state == resumed.state == DeploymentState.FAILED
    ado.run_pipeline.assert_called_once()


def test_state_cannot_be_reused_for_another_environment(tmp_path):
    ado = client()
    store = DeploymentStore(tmp_path / "deployment.json")
    provisioner = AzureDevOpsEnvironmentProvisioner(ado)
    provisioner.start_or_resume(
        EnvironmentSpec("first-env", "main", capacity_id="capacity-1"), store
    )

    with pytest.raises(ValueError, match="different environment"):
        provisioner.start_or_resume(
            EnvironmentSpec("second-env", "main", capacity_id="capacity-1"), store
        )


def test_invalid_apps_configuration_is_rejected():
    with pytest.raises(ValueError, match="apps must be supplied"):
        EnvironmentSpec("kingsway-e2e", "main", capacity_id="capacity-1", deploy_apps=True)


def test_workflow_stage_reuses_agent_result_and_exposes_workspace_artifact(tmp_path):
    ado = client()
    ado.get_pipeline_run.return_value = {
        "id": 42,
        "state": "completed",
        "result": "succeeded",
    }
    spec = EnvironmentSpec("kingsway-e2e", "test/kingsway", capacity_id="capacity-1")
    result = EnvironmentProvisioningStage(
        AzureDevOpsEnvironmentProvisioner(ado)
    ).execute(spec, DeploymentStore(tmp_path / "deployment.json"))

    assert result.success
    assert result.artifacts["workspace_names"]["gold"] == "temp-gold-kingsway-e2e"
