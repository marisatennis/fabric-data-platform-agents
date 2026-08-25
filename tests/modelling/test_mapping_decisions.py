from types import SimpleNamespace

import pytest

from data_platform_agents.modelling.mapping_decisions import (
    MappingDecisionError,
    apply_mapping_decisions,
)
from data_platform_agents.modelling.schemas.mapping_spec import (
    CustomBlock,
    FieldMapping,
    MappingSpec,
    SourceRef,
)


def _spec():
    return MappingSpec(
        target_id="gold.fact.f_sales_line", target_kind="fact", layer="gold",
        grain="one row per line",
        sources=[SourceRef(alias="src", system="pos", table="pos_order_line")],
        fields=[FieldMapping(
            target_field="Net revenue", source_fields=["src.net revenue"],
            data_type="decimal(18,2)", role="measure",
        )],
        custom=[CustomBlock(
            name="source_lineage_Net revenue", reason="No physical source column"
        )],
    )


def _catalog(status="approved"):
    return SimpleNamespace(decision_log_index=[SimpleNamespace(id="D-0001", status=status)])


def _overlay():
    return {"overlays": [{
        "target_id": "gold.fact.f_sales_line",
        "approval_refs": ["D-0001"],
        "reason": "Approved ex-VAT definition",
        "resolves": ["custom.source_lineage_Net revenue"],
        "field_overrides": {
            "Net revenue": {
                "target_field": "NetRevenue", "source_fields": [],
                "generated": "round(src.line_total / 1.2, 2)",
                "data_type": "decimal(18,2)", "role": "measure",
            }
        },
    }]}


def test_approved_decision_replaces_ambiguous_lineage_and_keeps_audit_ref():
    result = apply_mapping_decisions([_spec()], _overlay(), _catalog())[0]

    assert result.fields[0].target_field == "NetRevenue"
    assert result.fields[0].generated == "round(src.line_total / 1.2, 2)"
    assert [item.name for item in result.custom] == ["approved_mapping_decision"]
    assert result.custom[0].payload["approval_ref"] == "D-0001"


def test_unapproved_decision_cannot_change_executable_semantics():
    with pytest.raises(MappingDecisionError, match="must all be approved"):
        apply_mapping_decisions([_spec()], _overlay(), _catalog("proposed"))


def test_overlay_cannot_claim_to_resolve_unknown_finding():
    overlay = _overlay()
    overlay["overlays"][0]["resolves"] = ["custom.not_present"]

    with pytest.raises(MappingDecisionError, match="unknown findings"):
        apply_mapping_decisions([_spec()], overlay, _catalog())
