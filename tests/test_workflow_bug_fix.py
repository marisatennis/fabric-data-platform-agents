"""Tests for BugFixWorkflow's ticket-id handling (ADO #55656).

The CLI accepts --ticket-id as a string. ADO's REST API requires numeric
work-item IDs; non-numeric inputs (synthetic IDs, UUIDs, empty values)
must be accepted by the workflow but skip the ADO update step rather
than crashing on int().
"""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from data_platform_agents.build.workflows.base import WorkflowStatus
from data_platform_agents.build.workflows.bug_fix import BugFixWorkflow


@pytest.fixture
def workflow(mock_runtime):
    return BugFixWorkflow(mock_runtime)


def _stub_agent(success: bool = True, output: dict | None = None, artifacts: dict | None = None):
    """Build an agent stub whose .execute returns a passing AgentResult shape."""
    result = MagicMock()
    result.success = success
    result.error = None if success else "stubbed failure"
    result.output = output or {}
    result.artifacts = artifacts or {}
    return AsyncMock(return_value=result)


async def _drive_workflow(workflow: BugFixWorkflow, ticket_id):
    """Run the workflow with all upstream agents stubbed, returning the result."""
    # Stub the three pre-update steps to succeed.
    workflow.debug_engineer.execute = _stub_agent(output={"root_cause": {"affected_component": "config"}, "fixes": []})
    workflow.debug_engineer.analyze_notebook_failure = _stub_agent(output={"root_cause": {"affected_component": "config"}, "fixes": []})
    workflow.config_generator.execute = _stub_agent(artifacts={"yaml_config": "name: x\nlayer: silver\n"})
    workflow.validator.validate_yaml_config = _stub_agent()
    workflow.validator.execute = _stub_agent()
    workflow.ado_integrator.update_progress = AsyncMock(
        return_value=MagicMock(success=True, error=None, output={}, artifacts={})
    )

    return await workflow.execute(
        request="A pipeline broke",
        ticket_id=ticket_id,
        error_message="some error",
    )


class TestBugFixWorkflowNonNumericTickets:
    @pytest.mark.asyncio
    async def test_numeric_ticket_calls_ado_update(self, workflow):
        """A real numeric ADO ticket id should call update_progress."""
        result = await _drive_workflow(workflow, ticket_id="55656")
        assert result.status == WorkflowStatus.COMPLETED
        workflow.ado_integrator.update_progress.assert_awaited_once()
        # And it should have been called with the int form of the ticket id.
        called_kwargs = workflow.ado_integrator.update_progress.await_args.kwargs
        assert called_kwargs["ticket_id"] == 55656

    @pytest.mark.asyncio
    async def test_non_numeric_ticket_skips_ado_update_without_crashing(self, workflow):
        """A synthetic / string ticket id must not crash. ADO call is skipped."""
        result = await _drive_workflow(workflow, ticket_id="MANUAL-0")
        assert result.status == WorkflowStatus.COMPLETED
        workflow.ado_integrator.update_progress.assert_not_awaited()
        # And update_ticket step is not added either.
        step_names = [s.name for s in result.steps]
        assert "update_ticket" not in step_names

    @pytest.mark.asyncio
    async def test_uuid_ticket_skips_ado_update(self, workflow):
        result = await _drive_workflow(workflow, ticket_id="a3f1c4d2-1234-5678-9abc-def012345678")
        assert result.status == WorkflowStatus.COMPLETED
        workflow.ado_integrator.update_progress.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_whitespace_around_numeric_id_is_accepted(self, workflow):
        """A numeric id with surrounding whitespace should still be treated
        as a real ADO id (matches the str(...).strip().isdigit() check)."""
        result = await _drive_workflow(workflow, ticket_id="  12345 ")
        assert result.status == WorkflowStatus.COMPLETED
        workflow.ado_integrator.update_progress.assert_awaited_once()
        # int("  12345 ") works in Python — no quoting issue.
        assert workflow.ado_integrator.update_progress.await_args.kwargs["ticket_id"] == 12345

    @pytest.mark.asyncio
    async def test_empty_ticket_id_skips_update(self, workflow):
        result = await _drive_workflow(workflow, ticket_id="")
        assert result.status == WorkflowStatus.COMPLETED
        workflow.ado_integrator.update_progress.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_none_ticket_id_skips_update(self, workflow):
        result = await _drive_workflow(workflow, ticket_id=None)
        assert result.status == WorkflowStatus.COMPLETED
        workflow.ado_integrator.update_progress.assert_not_awaited()
