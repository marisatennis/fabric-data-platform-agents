"""Pytest configuration and fixtures."""

import pytest


@pytest.fixture
def mock_runtime():
    """Create a mock agent runtime for testing."""
    from unittest.mock import AsyncMock, MagicMock

    runtime = MagicMock()
    runtime.get_agent_config = MagicMock(return_value={
        "model": "gpt-4o-mini",
        "temperature": 0,
        "max_tokens": 1000,
    })
    runtime.call_model = AsyncMock(return_value={
        "content": "Test response",
        "tool_calls": None,
        "usage": {"total_tokens": 100},
    })
    return runtime


@pytest.fixture
def sample_mapping_spec():
    """Sample mapping specification for testing."""
    return {
        "table_name": "d_contact",
        "layer": "gold",
        "target_schema": "dimension",
        "description": "Contact dimension table",
        "load_mode": "incremental",
        "watermark_column": "last_modified_date",
        "sources": [
            {
                "name": "src",
                "catalog": "gold",
                "schema": "silver_salesforce",
                "table": "contact",
            }
        ],
        "fields": [
            {
                "name": "ContactID",
                "data_type": "string",
                "nullable": False,
                "is_natural_key": True,
                "source_expression": "contact_id",
            },
            {
                "name": "Name",
                "data_type": "string",
                "nullable": False,
                "is_natural_key": False,
                "source_expression": "name",
                "default": "Unknown",
            },
        ],
        "natural_keys": ["ContactID"],
    }


@pytest.fixture
def sample_yaml_config():
    """Sample YAML configuration for testing."""
    return """name: d_contact
layer: gold
target_schema: dimension
description: "Contact dimension table"

policies:
  optimisation:
    load_mode: merge
    merge_strategy: update_all
  orchestration:
    batch: 1
    order: 1
    active: true

incremental:
  filter_mode: watermark
  source_watermark_column: last_modified_date
  watermark_column: LastModifiedDate

sources:
  - name: src
    catalog: gold
    schema: silver_salesforce
    table: contact

stages:
  - name: build_contact
    mode: transformation
    columns:
      - name: ContactID
        data_type: string
        nullable: false
        inputs:
          - source: src
            column: contact_id
        description: "Contact ID"

      - name: Name
        data_type: string
        nullable: false
        default: "Unknown"
        inputs:
          - source: src
            column: name
        description: "Contact name"
"""
