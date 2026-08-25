"""Executable semantic approval gate tests."""

from data_platform_agents.core.semantic_contract import compare_executable_yaml


APPROVED = """
name: d_store
layer: gold
target_schema: dimension
description: approved prose
policies:
  optimisation:
    load_mode: overwrite
extensions:
  design_mapping: old/path.md
sources:
  - name: src
    schema: silver_store_master
    table: store
stages:
  - name: base
    mode: transformation
    columns:
      - name: StoreID
        inputs:
          - expression: uuid()
"""


def test_ignores_prose_and_mapping_document_location():
    generated = APPROVED.replace("approved prose", "different prose").replace(
        "old/path.md", "new/path.md"
    )

    result = compare_executable_yaml(generated, APPROVED)

    assert result["passed"]
    assert result["generated_fingerprint"] == result["approved_fingerprint"]


def test_rejects_load_mode_key_expression_and_extra_stage():
    generated = APPROVED.replace("load_mode: overwrite", "load_mode: merge").replace(
        "expression: uuid()", "expression: md5(src.store_id)"
    ) + """
  - name: ensure_sentinels
    extensions:
      stage_plugin: ensure_sentinels
"""

    result = compare_executable_yaml(generated, APPROVED)

    assert not result["passed"]
    detail = "\n".join(result["differences"])
    assert "load_mode" in detail
    assert "expression" in detail
    assert "stages" in detail
