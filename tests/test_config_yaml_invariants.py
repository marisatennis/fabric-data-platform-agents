"""Deterministic invariants for generated build YAML."""

from unittest.mock import AsyncMock, MagicMock

import pytest

from data_platform_agents.build.agents.config_generator import ConfigGenerator
from data_platform_agents.build.agents.pipeline_validator import PipelineValidator
from data_platform_agents.core.base_agent import AgentContext, AgentStatus


def _dimension_spec() -> dict:
    return {
        "table_name": "d_store",
        "target_schema": "dimension",
        "natural_keys": ["StoreNaturalID"],
        "fields": [
            {
                "target_name": "StoreID",
                "is_surrogate_key": True,
                "source_expression": "store_id",
            },
            {
                "target_name": "StoreNaturalID",
                "is_natural_key": True,
                "source_expression": "store_id",
            },
            {"target_name": "StoreName", "source_expression": "store_name"},
            {"target_name": "Region", "source_expression": "region"},
            {"target_name": "StoreFormat", "source_expression": "store_format"},
        ],
    }


def _dimension_yaml(
    surrogate_expression: str, *attributes: str, include_unknown: bool = True
) -> str:
    attribute_columns = "\n".join(
        f"""      - name: {name}
        inputs:
          - source: src
            column: {name.lower()}"""
        for name in attributes
    )
    sentinel_stage = """
  - name: seed_unknown
    extensions:
      stage_plugin: ensure_sentinels
      records:
        - StoreID: UNKNOWN
          StoreNaturalID: UNKNOWN
""" if include_unknown else ""
    return f"""name: d_store
layer: gold
target_schema: dimension
stages:
  - name: build
    columns:
      - name: StoreID
        is_surrogate_key: true
        inputs:
          - expression: "{surrogate_expression}"
      - name: StoreNaturalID
        natural: true
        inputs:
          - source: src
            column: store_id
{attribute_columns}
{sentinel_stage}
"""


@pytest.mark.asyncio
async def test_dimension_missing_documented_attributes_fails_before_llm(mock_runtime):
    """Skeleton dimensions are client-visible data loss, so an LLM cannot waive it."""
    validator = PipelineValidator(mock_runtime)
    context = AgentContext(
        workflow_id="dimension-completeness",
        artifacts={
            "mapping_spec": _dimension_spec(),
            "yaml_config": _dimension_yaml("md5(src.store_id)"),
        },
    )

    result = await validator.execute("validate", context)

    assert result.status is AgentStatus.FAILED
    assert "StoreName, Region, StoreFormat" in result.error
    mock_runtime.call_model.assert_not_awaited()


@pytest.mark.asyncio
async def test_uuid_surrogate_key_fails_deterministic_validation(mock_runtime):
    """A rebuild must never re-key a dimension and orphan existing facts."""
    validator = PipelineValidator(mock_runtime)
    context = AgentContext(
        workflow_id="unstable-surrogate",
        artifacts={
            "mapping_spec": _dimension_spec(),
            "yaml_config": _dimension_yaml(
                "uuid()", "StoreName", "Region", "StoreFormat"
            ),
        },
    )

    result = await validator.execute("validate", context)

    assert result.status is AgentStatus.FAILED
    assert "non-deterministic uuid()" in result.error
    assert "md5(natural_key)" in result.error
    mock_runtime.call_model.assert_not_awaited()


def test_md5_of_documented_natural_key_passes_deterministic_checks():
    """The stable surrogate-key idiom must remain accepted."""
    errors = PipelineValidator._deterministic_validation_errors(
        _dimension_yaml(
            "md5(src.store_id)", "StoreName", "Region", "StoreFormat"
        ),
        _dimension_spec(),
    )

    assert errors == []


def test_dimension_without_unknown_member_fails_deterministic_validation():
    """Facts default to UNKNOWN, so a dimension missing that join target loses rows."""
    errors = PipelineValidator._deterministic_validation_errors(
        _dimension_yaml(
            "md5(src.store_id)",
            "StoreName",
            "Region",
            "StoreFormat",
            include_unknown=False,
        ),
        _dimension_spec(),
    )

    assert errors == [
        "Dimension 'd_store' must seed an UNKNOWN member via ensure_sentinels "
        "with surrogate and natural keys set to 'UNKNOWN'"
    ]


def test_md5_of_non_natural_attribute_is_rejected():
    """Using md5 alone is insufficient when it hashes a mutable attribute."""
    errors = PipelineValidator._deterministic_validation_errors(
        _dimension_yaml(
            "md5(src.store_name)", "StoreName", "Region", "StoreFormat"
        ),
        _dimension_spec(),
    )

    assert errors == [
        "Surrogate key column 'StoreID' must hash a documented natural key with md5(...)"
    ]


@pytest.mark.asyncio
async def test_same_mapping_uses_identical_zero_temperature_requests():
    """Identical build inputs should use greedy decoding on every generation."""
    runtime = MagicMock()
    runtime.get_agent_config.return_value = {
        "model": "test-model",
        "temperature": 0.9,
        "max_tokens": 1234,
    }
    runtime.call_model = AsyncMock(
        return_value={"content": "name: d_store", "usage": {"total_tokens": 1}}
    )
    generator = ConfigGenerator(runtime)
    messages = [{"role": "user", "content": "same mapping"}]

    first = await generator._call_model(messages)
    second = await generator._call_model(messages)

    assert first == second
    assert runtime.call_model.await_count == 2
    first_call, second_call = runtime.call_model.await_args_list
    assert first_call.kwargs == second_call.kwargs
    assert first_call.kwargs["temperature"] == 0


def test_config_generator_is_a_pure_transformation_without_tools():
    """The workflow owns persistence; generation only returns an artifact."""
    runtime = MagicMock()
    generator = ConfigGenerator(runtime)

    assert generator._tools == []


@pytest.mark.asyncio
async def test_config_generator_fails_cleanly_on_empty_model_response():
    runtime = MagicMock()
    runtime.get_agent_config.return_value = {}
    runtime.call_model = AsyncMock(return_value={"content": None})

    result = await ConfigGenerator(runtime).execute(
        "generate", AgentContext(workflow_id="empty-response")
    )

    assert result.status is AgentStatus.FAILED
    assert result.error == "Config generator returned no YAML content"
