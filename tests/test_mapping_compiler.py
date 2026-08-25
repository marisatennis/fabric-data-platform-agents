"""Deterministic mapping assessment and compilation gates."""

from unittest.mock import MagicMock

import pytest
import yaml

from data_platform_agents.build.agents.config_generator import ConfigGenerator
from data_platform_agents.build.tools.mapping_compiler import (
    MappingCompilationError,
    assess_mapping,
    compile_mapping,
)
from data_platform_agents.core.base_agent import AgentContext, AgentStatus
from data_platform_agents.modelling.schemas.mapping_spec import (
    CustomBlock,
    FieldMapping,
    JoinEdge,
    MappingSpec,
    SourceRef,
)


def _sales_spec(**updates) -> MappingSpec:
    values = {
        "target_id": "gold.fact.f_sales_line",
        "target_kind": "fact",
        "layer": "gold",
        "grain": "one row per order line",
        "sources": [
            SourceRef(alias="src", system="pos", table="pos_order_line"),
            SourceRef(alias="ord", system="pos", table="pos_order"),
            SourceRef(alias="d_store", system="dimension", table="gold.dimension.d_store"),
        ],
        "fields": [
            FieldMapping(target_field="SalesLineNaturalID", data_type="string",
                         role="natural", source_fields=["src.order_line_id"],
                         nullable=False),
            FieldMapping(target_field="FK_StoreID", data_type="string", role="foreign",
                         source_fields=["d_store.StoreID"], references="d_store.StoreID",
                         nullable=False, default="Unknown"),
            FieldMapping(target_field="NetRevenue", data_type="decimal(18,2)",
                         role="measure", generated="round(src.line_total / 1.2, 2)",
                         nullable=False, default="0.00"),
        ],
        "joins": [
            JoinEdge(left="src.order_id", right="ord.order_id"),
            JoinEdge(kind="lookup", left="ord.store_id", right="d_store.StoreNaturalID"),
        ],
    }
    values.update(updates)
    return MappingSpec(**values)


def test_proven_mapping_compiles_without_model_judgement():
    spec = _sales_spec()

    config = yaml.safe_load(compile_mapping(spec))

    assert assess_mapping(spec).status == "proven"
    assert config["policies"]["optimisation"] == {"load_mode": "overwrite"}
    assert config["sources"][0] == {
        "name": "src", "catalog": "gold", "schema": "silver_pos",
        "table": "pos_order_line",
    }
    assert config["stages"][0]["joins"][0]["conditions"] == [
        {"left": "src.order_id", "right": "order_id", "operator": "="}
    ]
    revenue = next(c for c in config["stages"][0]["columns"]
                   if c["name"] == "NetRevenue")
    assert revenue["inputs"] == [{"expression": "round(src.line_total / 1.2, 2)"}]


def test_scd2_system_columns_are_owned_by_writer_policy():
    spec = _sales_spec(
        target_id="gold.dimension.d_product",
        target_kind="dimension",
        scd="scd2",
        fields=[
            FieldMapping(target_field="ProductNaturalID", data_type="string",
                         role="natural", source_fields=["src.sku"], nullable=False),
            FieldMapping(target_field="ProductName", data_type="string",
                         source_fields=["src.product_name"]),
            FieldMapping(target_field="Valid_From", data_type="timestamp",
                         role="scd2", generated="SYSTEM_MANAGED"),
        ],
        sources=[SourceRef(alias="src", system="product_master", table="product")],
        joins=[],
    )

    config = yaml.safe_load(compile_mapping(spec))

    assert config["policies"]["optimisation"]["merge_strategy"] == "scd_type2"
    assert "Valid_From" not in {
        column["name"] for column in config["stages"][0]["columns"]
    }


def test_multi_source_without_join_is_blocked():
    spec = _sales_spec(joins=[])

    assessment = assess_mapping(spec)

    assert assessment.status == "blocked"
    assert any(f.subject == "joins" for f in assessment.findings)
    with pytest.raises(MappingCompilationError, match="consolidation join"):
        compile_mapping(spec)


def test_foreign_key_without_lookup_is_blocked():
    spec = _sales_spec(joins=[JoinEdge(left="src.order_id", right="ord.order_id")])

    with pytest.raises(MappingCompilationError, match="foreign key lookup"):
        compile_mapping(spec)


def test_custom_logic_requires_a_decision_reference():
    blocked = _sales_spec(custom=[CustomBlock(
        name="vat_treatment", reason="Finance definition is engagement-specific"
    )])
    approved = _sales_spec(custom=[CustomBlock(
        name="vat_treatment", reason="Finance definition is engagement-specific",
        payload={"approval_ref": "D-0001"},
    )])

    assert assess_mapping(blocked).status == "blocked"
    assert assess_mapping(approved).status == "assessed"
    assert assess_mapping(approved).buildable


@pytest.mark.asyncio
async def test_config_generator_bypasses_llm_for_typed_contract():
    runtime = MagicMock()
    result = await ConfigGenerator(runtime).execute(
        "generate",
        AgentContext(workflow_id="typed", artifacts={"mapping_spec": _sales_spec()}),
    )

    assert result.status is AgentStatus.COMPLETED
    assert yaml.safe_load(result.output)["name"] == "f_sales_line"
    assert result.artifacts["mapping_assessment"].status == "proven"
    runtime.call_model.assert_not_called()
