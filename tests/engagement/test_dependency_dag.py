"""Dependency planning tests (#60432)."""

from __future__ import annotations

import pytest

from data_platform_agents.engagement.dependency_dag import (
    DependencyGraphError,
    build_dependency_plan,
)
from data_platform_agents.modelling.schemas.mapping_spec import (
    FieldMapping,
    MappingSpec,
    MappingSpecPackage,
    SourceRef,
)


def _spec(target_id, *, source=None, reference=None):
    kind = "fact" if ".fact." in target_id else (
        "dimension" if ".dimension." in target_id else "silver_entity"
    )
    fields = [
        FieldMapping(
            target_field="id",
            source_fields=["src.id"],
            data_type="string",
            role="natural",
        )
    ]
    if reference:
        fields.append(
            FieldMapping(
                target_field="foreign_id",
                source_fields=["src.foreign_id"],
                data_type="string",
                role="foreign",
                references=reference,
            )
        )
    return MappingSpec(
        target_id=target_id,
        target_kind=kind,
        layer="silver" if kind == "silver_entity" else "gold",
        grain="one row per id",
        sources=[SourceRef(alias="src", system="test", table=source or "bronze.table")],
        fields=fields,
    )


def test_dependency_plan_emits_stable_topological_waves():
    package = MappingSpecPackage(
        specs=[
            _spec("gold.fact.f_sales", source="silver.crm.customer", reference="d_customer.id"),
            _spec("gold.dimension.d_customer", source="silver.crm.customer"),
            _spec("silver.crm.customer"),
            _spec("silver.crm.product"),
        ]
    )

    plan = build_dependency_plan(package)

    assert plan.waves == [
        ["silver.crm.customer", "silver.crm.product"],
        ["gold.dimension.d_customer"],
        ["gold.fact.f_sales"],
    ]
    assert plan.dependencies["gold.fact.f_sales"] == [
        "gold.dimension.d_customer",
        "silver.crm.customer",
    ]


def test_missing_internal_dependency_fails_closed():
    package = MappingSpecPackage(
        specs=[_spec("gold.fact.f_sales", reference="d_missing.id")]
    )
    with pytest.raises(DependencyGraphError, match="no target"):
        build_dependency_plan(package)


def test_dependency_cycle_is_rejected_with_members():
    package = MappingSpecPackage(
        specs=[
            _spec("gold.dimension.d_a", reference="d_b.id"),
            _spec("gold.dimension.d_b", reference="d_a.id"),
        ]
    )
    with pytest.raises(DependencyGraphError, match="dependency cycle.*d_a.*d_b"):
        build_dependency_plan(package)
