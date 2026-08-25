"""Tests for the inline-step instrumentation fix (ADO #56365).

Covers:
- _run_inline_step records non-zero duration when the work takes time
- _run_inline_step mirrors the artifact into BOTH context.artifacts and
  result.artifacts (the bug being fixed)
- _run_inline_step accepts both sync and async work callables
- _run_inline_step surfaces exceptions as failed steps with detail
- _assert_table_built fails when row count is 0
- _assert_table_built retries on transient SQL errors then fails when budget
  exhausted (no more silent-success "row count unavailable")
- _assert_table_built fails when the table doesn't exist
"""

from __future__ import annotations

import asyncio
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from data_platform_agents.core.base_agent import AgentContext
from data_platform_agents.build.workflows.base import WorkflowStatus
from data_platform_agents.build.workflows.end_to_end_table import EndToEndTableWorkflow


@pytest.fixture
def workflow(mock_runtime):
    return EndToEndTableWorkflow(mock_runtime)


@pytest.fixture
def ctx_and_result(workflow):
    """A workflow result + context for inline-step probes."""
    result = workflow._create_result("test")
    ctx = AgentContext(workflow_id=result.workflow_id, artifacts={})
    return ctx, result


class TestInlineStepInstrumentation:
    @pytest.mark.asyncio
    async def test_records_non_zero_duration_for_async_work(
        self, workflow, ctx_and_result
    ):
        ctx, result = ctx_and_result

        async def slow_work():
            await asyncio.sleep(0.05)
            return True, "did 50ms of work"

        ok, detail = await workflow._run_inline_step(
            result, ctx, "slow_step", "TestAgent", slow_work
        )
        assert ok is True
        assert detail == "did 50ms of work"
        assert len(result.steps) == 1
        step = result.steps[0]
        # Duration should reflect the real ~50ms sleep, not 0ms.
        assert step.duration_ms >= 40, (
            f"expected duration >= 40ms, got {step.duration_ms}ms — "
            "step is being added AFTER the work again (#56365)"
        )

    @pytest.mark.asyncio
    async def test_records_non_zero_duration_for_sync_work(
        self, workflow, ctx_and_result
    ):
        ctx, result = ctx_and_result

        def busy_work():
            import time
            time.sleep(0.03)
            return True, "did 30ms of work"

        ok, detail = await workflow._run_inline_step(
            result, ctx, "busy_step", "TestAgent", busy_work
        )
        assert ok is True
        assert result.steps[0].duration_ms >= 20

    @pytest.mark.asyncio
    async def test_artifact_lands_in_both_context_and_result(
        self, workflow, ctx_and_result
    ):
        ctx, result = ctx_and_result
        await workflow._run_inline_step(
            result, ctx, "named_step", "X",
            lambda: (True, "interesting_detail"),
            artifact_key="my_check",
        )
        assert ctx.artifacts["my_check"] == "interesting_detail"
        # The bug: previously only context.artifacts got the value; result.artifacts
        # was empty so the PR-result print loop never saw it.
        assert result.artifacts.get("my_check") == "interesting_detail"

    @pytest.mark.asyncio
    async def test_failure_is_recorded_as_failed_step(
        self, workflow, ctx_and_result
    ):
        ctx, result = ctx_and_result
        ok, detail = await workflow._run_inline_step(
            result, ctx, "fail_step", "X",
            lambda: (False, "deliberate failure"),
        )
        assert ok is False
        assert detail == "deliberate failure"
        # Step should be recorded with the failure detail
        assert len(result.steps) == 1
        assert "deliberate failure" in (result.steps[0].error or "")

    @pytest.mark.asyncio
    async def test_exception_becomes_failure_with_type_in_detail(
        self, workflow, ctx_and_result
    ):
        ctx, result = ctx_and_result

        def boom():
            raise RuntimeError("kaboom")

        ok, detail = await workflow._run_inline_step(
            result, ctx, "boom_step", "X", boom
        )
        assert ok is False
        assert "RuntimeError" in detail and "kaboom" in detail


class TestAssertTableBuilt:
    """The row-count check is no longer best-effort — it must fail when the
    table is empty or the SQL endpoint can't be reached after the retry
    budget is spent."""

    @pytest.mark.asyncio
    async def test_returns_false_when_table_does_not_exist(self, workflow):
        with patch(
            "data_platform_agents.build.tools.fabric_tools.FabricClient"
        ) as mock_client_cls:
            mock_client = MagicMock()
            mock_client.validate_table_exists = AsyncMock(return_value=False)
            mock_client_cls.return_value = mock_client
            ok, detail = await workflow._assert_table_built("ghost", schema="crm")
        assert ok is False
        assert "does not exist" in detail

    @pytest.mark.asyncio
    async def test_returns_false_when_row_count_is_zero(self, workflow):
        with (
            patch("data_platform_agents.build.tools.fabric_tools.FabricClient") as mock_cls,
            patch(
                "data_platform_agents.build.tools.fabric_tools.execute_sql_query.func",
                new_callable=AsyncMock,
                return_value={"rows": [[0]], "error": None},
            ),
        ):
            mock_client = MagicMock()
            mock_client.validate_table_exists = AsyncMock(return_value=True)
            mock_client.refresh_sql_endpoint_metadata = AsyncMock(return_value=True)
            mock_cls.return_value = mock_client
            ok, detail = await workflow._assert_table_built("empty", schema="crm")
        assert ok is False
        assert "0 rows" in detail

    @pytest.mark.asyncio
    async def test_returns_true_with_row_count_when_populated(self, workflow):
        with (
            patch("data_platform_agents.build.tools.fabric_tools.FabricClient") as mock_cls,
            patch(
                "data_platform_agents.build.tools.fabric_tools.execute_sql_query.func",
                new_callable=AsyncMock,
                return_value={"rows": [[42]], "error": None},
            ),
        ):
            mock_client = MagicMock()
            mock_client.validate_table_exists = AsyncMock(return_value=True)
            mock_client.refresh_sql_endpoint_metadata = AsyncMock(return_value=True)
            mock_cls.return_value = mock_client
            ok, detail = await workflow._assert_table_built("full", schema="crm")
        assert ok is True
        assert "42 rows" in detail

    @pytest.mark.asyncio
    async def test_row_count_fails_after_budget_exhausted(self, workflow, monkeypatch):
        # Tighten retry parameters so the test is fast.
        monkeypatch.setattr(workflow, "_assert_row_count_retries", 2)
        monkeypatch.setattr(workflow, "_assert_row_count_backoff_seconds", 0.0)

        with (
            patch("data_platform_agents.build.tools.fabric_tools.FabricClient") as mock_cls,
            patch(
                "data_platform_agents.build.tools.fabric_tools.execute_sql_query.func",
                new_callable=AsyncMock,
                side_effect=RuntimeError("transient sql lag"),
            ) as mock_sql,
        ):
            mock_client = MagicMock()
            mock_client.validate_table_exists = AsyncMock(return_value=True)
            mock_client.refresh_sql_endpoint_metadata = AsyncMock(return_value=True)
            mock_cls.return_value = mock_client
            ok, detail = await workflow._assert_table_built("lagging", schema="crm")

        assert ok is False
        assert "row count unavailable" in detail
        # Initial attempt + 2 retries = 3 total calls.
        assert mock_sql.call_count == 3

    @pytest.mark.asyncio
    async def test_row_count_recovers_after_transient_failure(self, workflow, monkeypatch):
        monkeypatch.setattr(workflow, "_assert_row_count_retries", 2)
        monkeypatch.setattr(workflow, "_assert_row_count_backoff_seconds", 0.0)

        # First call raises, second returns 7 rows.
        calls = {"n": 0}

        async def flaky_sql(**kwargs):
            calls["n"] += 1
            if calls["n"] == 1:
                raise RuntimeError("first attempt blip")
            return {"rows": [[7]], "error": None}

        with (
            patch("data_platform_agents.build.tools.fabric_tools.FabricClient") as mock_cls,
            patch(
                "data_platform_agents.build.tools.fabric_tools.execute_sql_query.func",
                new=flaky_sql,
            ),
        ):
            mock_client = MagicMock()
            mock_client.validate_table_exists = AsyncMock(return_value=True)
            mock_client.refresh_sql_endpoint_metadata = AsyncMock(return_value=True)
            mock_cls.return_value = mock_client
            ok, detail = await workflow._assert_table_built("flaky", schema="crm")

        assert ok is True
        assert "7 rows" in detail
        assert calls["n"] == 2
