"""The mapping contract — the typed seam between modelling and build (#58347).

These tests pin the invariants that make the seam trustworthy. Each maps to a
Kingsway finding the old prose artifact allowed:

- A4  — a spec with no field mappings must fail at emit, not in the parser.
- A4b — a foreign key must declare its target, so joins are built not guessed.
- A5  — sources are physical (system + table), not catalogue slugs.
- B6  — every target column must say where it comes from (no skeleton dims).

The renderer tests prove the human ``.md`` is a faithful projection of the
structure, so the deliverable and the contract cannot drift.
"""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from data_platform_agents.modelling.mapping_spec_render import render_spec
from data_platform_agents.modelling.schemas.mapping_spec import (
    CustomBlock,
    DQRule,
    FieldMapping,
    JoinEdge,
    MappingSpec,
    MappingSpecPackage,
    SourceRef,
    Stage,
)


def _fm(target, **kw):
    kw.setdefault("data_type", "string")
    return FieldMapping(target_field=target, **kw)


def _spec(**kw):
    kw.setdefault("target_id", "gold.dimension.d_store")
    kw.setdefault("target_kind", "dimension")
    kw.setdefault("layer", "gold")
    kw.setdefault("grain", "one row per store")
    kw.setdefault("sources", [SourceRef(alias="s", system="vista", table="silver.pos_store")])
    kw.setdefault("fields", [
        _fm("store_key", role="surrogate", generated="md5(store_id)", nullable=False),
        _fm("store_id", role="natural", source_fields=["store_id"], nullable=False),
        _fm("store_name", source_fields=["name"]),
    ])
    return MappingSpec(**kw)


# ---------------------------------------------------------------- field-level

class TestFieldMappingInvariants:
    def test_a_foreign_key_must_declare_its_target(self):
        """A4b: a fact FK with no `references` used to compile to an empty join."""
        with pytest.raises(ValidationError, match="foreign.*references"):
            _fm("FK_StoreID", role="foreign")

    def test_a_foreign_key_with_a_target_is_valid(self):
        f = _fm("FK_StoreID", role="foreign", source_fields=["store_id"],
                references="d_store.store_key")
        assert f.references == "d_store.store_key"

    def test_references_without_a_foreign_role_is_rejected(self):
        with pytest.raises(ValidationError, match="references.*not 'foreign'"):
            _fm("store_name", source_fields=["name"], references="d_store.store_key")

    def test_every_column_must_say_where_it_comes_from(self):
        """B6: the skeleton-dimension bug — a column with no source and no
        generator is exactly how attributes silently vanished."""
        with pytest.raises(ValidationError, match="neither .source_fields. nor .generated"):
            _fm("region")

    def test_a_column_cannot_be_both_mapped_and_generated(self):
        with pytest.raises(ValidationError, match="both mapped and generated"):
            _fm("store_key", source_fields=["store_id"], generated="md5(store_id)")

    def test_a_generated_column_needs_no_source(self):
        f = _fm("store_key", role="surrogate", generated="md5(store_id)")
        assert f.source_fields == []

    def test_a_target_can_consolidate_several_source_fields(self):
        f = _fm("full_name", source_fields=["first_name", "last_name"])
        assert len(f.source_fields) == 2


# ----------------------------------------------------------------- spec-level

class TestSpecInvariants:
    def test_a_spec_with_no_fields_is_not_buildable(self):
        """A4: a design doc masquerading as a mapping — MappingParser used to
        discover this only after a workspace was leased."""
        with pytest.raises(ValidationError, match="no field mappings"):
            _spec(fields=[])

    def test_incremental_load_must_name_its_watermark(self):
        with pytest.raises(ValidationError, match="incremental.*watermark"):
            _spec(load_mode="incremental")

    def test_incremental_with_a_watermark_is_valid(self):
        spec = _spec(load_mode="incremental", watermark="updated_at",
                     fields=[_fm("id", role="natural", source_fields=["id"], nullable=False),
                             _fm("updated_at", role="watermark", source_fields=["updated_at"])])
        assert spec.watermark == "updated_at"

    def test_a_join_referencing_an_undeclared_source_is_rejected(self):
        with pytest.raises(ValidationError, match="alias 'ghost'.*not among"):
            _spec(
                target_id="gold.fact.f_sales_line", target_kind="fact",
                grain="one row per order line",
                sources=[SourceRef(alias="ol", system="vista", table="silver.pos_order_line")],
                fields=[_fm("order_line_id", role="natural",
                            source_fields=["order_line_id"], nullable=False),
                        _fm("qty", role="measure", source_fields=["qty"])],
                joins=[JoinEdge(left="ol.store_id", right="ghost.store_id")])

    def test_a_valid_multi_source_fact_carries_its_joins(self):
        spec = _spec(
            target_id="gold.fact.f_sales_line", target_kind="fact",
            grain="one row per order line",
            sources=[SourceRef(alias="ol", system="vista", table="silver.pos_order_line"),
                     SourceRef(alias="o", system="vista", table="silver.pos_order")],
            fields=[_fm("order_line_id", role="natural",
                        source_fields=["order_line_id"], nullable=False),
                    _fm("FK_StoreID", role="foreign", source_fields=["store_id"],
                        references="d_store.store_key"),
                    _fm("qty", role="measure", source_fields=["qty"])],
            joins=[JoinEdge(kind="consolidate", left="ol.order_id", right="o.order_id")])
        assert spec.foreign_keys[0].references == "d_store.store_key"
        assert spec.natural_keys == ["order_line_id"]


class TestMappingSpecPackage:
    def test_json_round_trip_preserves_the_versioned_contract(self):
        package = MappingSpecPackage(specs=[_spec()])
        restored = MappingSpecPackage.model_validate_json(package.model_dump_json())
        assert restored == package
        assert restored.spec_for("gold.dimension.d_store") == package.specs[0]

    def test_duplicate_targets_are_rejected(self):
        with pytest.raises(ValidationError, match="duplicate targets"):
            MappingSpecPackage(specs=[_spec(), _spec()])


# ------------------------------------------------------------------- physical

class TestPhysicalSources:
    def test_sources_are_physical_system_and_table(self):
        """A5: the mapper used to cite a catalogue slug for a physically
        differently-named table."""
        spec = _spec(sources=[SourceRef(alias="p", system="product_master",
                                        table="bronze_product_master.products")])
        assert spec.sources[0].table == "bronze_product_master.products"


# ------------------------------------------------------------------- renderer

class TestRenderProjection:
    def test_rendered_markdown_carries_the_field_table(self):
        md = render_spec(_spec()).content
        assert "#### Field Mapping" in md
        assert "store_name" in md
        assert "| Source System |" in md

    def test_generated_columns_show_their_expression_not_a_blank_source(self):
        md = render_spec(_spec()).content
        assert "`md5(store_id)`" in md

    def test_join_graph_is_rendered_from_real_edges(self):
        spec = _spec(
            target_id="gold.fact.f_sales_line", target_kind="fact",
            grain="one row per order line",
            sources=[SourceRef(alias="ol", system="vista", table="silver.pos_order_line"),
                     SourceRef(alias="o", system="vista", table="silver.pos_order")],
            fields=[_fm("order_line_id", role="natural",
                        source_fields=["order_line_id"], nullable=False),
                    _fm("qty", role="measure", source_fields=["qty"])],
            joins=[JoinEdge(kind="consolidate", left="ol.order_id", right="o.order_id")])
        md = render_spec(spec).content
        assert "#### Join Graph" in md
        assert "`ol.order_id`" in md and "`o.order_id`" in md

    def test_no_join_graph_section_when_there_are_no_joins(self):
        assert "#### Join Graph" not in render_spec(_spec()).content

    def test_custom_blocks_render_as_needs_review(self):
        spec = _spec(custom=[CustomBlock(name="late_arriving_dim",
                                         reason="source lags the fact by a day")])
        md = render_spec(spec).content
        assert "Custom Constructs (needs review)" in md
        assert "late_arriving_dim" in md
        assert "source lags the fact" in md

    def test_dq_rules_render_with_their_finding_tag(self):
        spec = _spec(dq_rules=[DQRule(field="store_id", check="unique",
                                      finding="DQ-002")])
        md = render_spec(spec).content
        assert "`store_id` — `unique` → `reject` (see DQ-002)" in md

    def test_stage_chain_renders_declared_stages(self):
        spec = _spec(stages=[Stage(kind="dedupe_latest",
                                   options={"natural_keys": ["store_id"]})])
        md = render_spec(spec).content
        assert "`dedupe_latest`" in md
        assert "natural_keys" in md

    def test_path_is_layer_and_target_scoped(self):
        assert render_spec(_spec()).path == "design/mapping/gold/d_store.md"
