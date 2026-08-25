"""Tests for the modelling judgement overlay (LLM prose refinement).

The load-bearing property is *structural invariance*: narration may rewrite a
finding's prose but never its id / source / severity. These tests pin that down
both at the pure-helper level and through the SourceProfiler agent method.
"""

from __future__ import annotations

import json

import pytest

from data_platform_agents.core.base_agent import AgentContext
from data_platform_agents.discovery.schemas import DataQualityFinding, Owner
from data_platform_agents.modelling.agents.mapper import SourceToTargetMapper
from data_platform_agents.modelling.agents.modeller import Modeller
from data_platform_agents.modelling.agents.source_profiler import SourceProfiler
from data_platform_agents.modelling.judgement import (
    apply_narration,
    apply_types,
    parse_join_resolution,
    parse_natural_key_resolution,
    parse_lineage,
    parse_narration,
    parse_types,
    render_join_prompt,
    render_natural_key_prompt,
    render_lineage_prompt,
    render_narration_prompt,
    render_type_prompt,
    string_default_columns,
)
from data_platform_agents.modelling.mapping import needs_lineage_resolution, render_all
from data_platform_agents.modelling.profiling import SourceProfileReport
from data_platform_agents.modelling.profiling.profiler import ColumnProfile, TableProfile
from data_platform_agents.modelling.schemas import (
    LogicalColumn,
    LogicalEntity,
    LogicalModel,
)


@pytest.fixture
def _owner() -> Owner:
    return Owner(name="Dana Okoro", role="Data Owner", email="dana@example.com")


@pytest.fixture
def _findings(_owner: Owner) -> list[DataQualityFinding]:
    return [
        DataQualityFinding(id="DQ-001", source_id="S-001", issue="null customer_id 12%",
                           severity="high", owner=_owner, remediation="backfill"),
        DataQualityFinding(id="DQ-002", source_id="S-001", issue="dup rows",
                           severity="medium", owner=_owner, remediation="dedupe"),
    ]


@pytest.fixture
def _report() -> SourceProfileReport:
    return SourceProfileReport(
        system_name="POS",
        tables=[TableProfile(table="orders", row_count=1000, sampled=False, columns=[])],
    )


class TestRenderPrompt:
    def test_prompt_carries_ids_severity_and_source(self, _report, _findings):
        prompt = render_narration_prompt(_report, _findings)
        assert "DQ-001" in prompt and "DQ-002" in prompt
        assert "[high]" in prompt and "source=S-001" in prompt
        assert "POS" in prompt


class TestParseNarration:
    def test_valid_object(self):
        raw = json.dumps({"DQ-001": {"issue": "12% of orders lack a customer id",
                                     "remediation": "Backfill from the CRM export"}})
        assert parse_narration(raw) == {
            "DQ-001": {"issue": "12% of orders lack a customer id",
                       "remediation": "Backfill from the CRM export"}
        }

    def test_prose_wrapped_in_chatter_is_extracted(self):
        raw = 'Sure!\n{"DQ-001": {"issue": "x"}}\nHope that helps.'
        assert parse_narration(raw) == {"DQ-001": {"issue": "x"}}

    def test_garbage_returns_empty(self):
        assert parse_narration("no json here") == {}
        assert parse_narration("") == {}
        assert parse_narration("{not valid json}") == {}

    def test_non_prose_keys_are_dropped(self):
        raw = json.dumps({"DQ-001": {"severity": "low", "source_id": "S-999",
                                     "issue": "kept"}})
        assert parse_narration(raw) == {"DQ-001": {"issue": "kept"}}

    def test_empty_and_nonstring_values_dropped(self):
        raw = json.dumps({"DQ-001": {"issue": "   ", "remediation": 5}})
        assert parse_narration(raw) == {}


class TestApplyNarration:
    def test_prose_is_updated(self, _findings):
        out = apply_narration(_findings, {"DQ-001": {"issue": "clearer", "remediation": "fix"}})
        assert out[0].issue == "clearer"
        assert out[0].remediation == "fix"

    def test_structural_fields_never_change(self, _findings):
        # Even if the model tries to smuggle structure in, only prose is applied.
        out = apply_narration(_findings, {"DQ-001": {"issue": "clearer"}})
        for before, after in zip(_findings, out):
            assert (after.id, after.source_id, after.severity) == (
                before.id, before.source_id, before.severity
            )

    def test_missing_field_keeps_original(self, _findings):
        out = apply_narration(_findings, {"DQ-001": {"issue": "only issue changed"}})
        assert out[0].remediation == "backfill"  # unchanged

    def test_unrefined_findings_pass_through(self, _findings):
        out = apply_narration(_findings, {"DQ-001": {"issue": "x"}})
        assert out[1] == _findings[1]  # DQ-002 untouched

    def test_empty_refined_is_identity(self, _findings):
        assert apply_narration(_findings, {}) == _findings


@pytest.mark.asyncio
class TestNarrateFindingsAgent:
    @pytest.fixture
    def agent(self, mock_runtime) -> SourceProfiler:
        return SourceProfiler(mock_runtime)

    async def test_refines_prose_from_model(self, agent, mock_runtime, _report, _findings):
        mock_runtime.call_model.return_value = {
            "content": json.dumps({"DQ-001": {"issue": "12% of orders have no customer"}}),
        }
        out = await agent.narrate_findings(_report, _findings)
        assert out[0].issue == "12% of orders have no customer"
        # structure preserved across the whole list
        for before, after in zip(_findings, out):
            assert (after.id, after.source_id, after.severity) == (
                before.id, before.source_id, before.severity
            )

    async def test_degrades_when_model_raises(self, agent, mock_runtime, _report, _findings):
        mock_runtime.call_model.side_effect = RuntimeError("backend down")
        out = await agent.narrate_findings(_report, _findings)
        assert out == _findings  # deterministic findings survive

    async def test_empty_findings_short_circuits(self, agent, mock_runtime, _report):
        out = await agent.narrate_findings(_report, [])
        assert out == []
        mock_runtime.call_model.assert_not_called()


@pytest.mark.asyncio
class TestExecuteOptIn:
    """Narration is opt-in via metadata — default runs stay deterministic."""

    async def test_execute_does_not_narrate_by_default(
        self, mock_runtime, catalog, crm_source
    ):
        agent = SourceProfiler(mock_runtime)
        ctx = AgentContext(
            workflow_id="wf",
            artifacts={"catalog": catalog, "source_id": "S-001", "connector": crm_source},
        )
        await agent.execute("Profile S-001", ctx)
        mock_runtime.call_model.assert_not_called()


# --------------------------------------------------------------------------- #
# Lineage disambiguation (SourceToTargetMapper)
# --------------------------------------------------------------------------- #


@pytest.fixture
def _ambiguous_col() -> LogicalColumn:
    # plain descriptive column, no key role, no "From x.y" hint → name-guess
    return LogicalColumn(name="customer_name", data_type="string")


@pytest.fixture
def _lineage_model(_ambiguous_col) -> LogicalModel:
    entity = LogicalEntity(
        id="d_customer",
        kind="dimension",
        grain="one row per customer",
        columns=[
            LogicalColumn(name="customer_sk", data_type="bigint", key="surrogate"),
            LogicalColumn(name="customer_id", data_type="string", key="natural"),
            _ambiguous_col,
            LogicalColumn(name="region", data_type="string",
                          description="From crm.cust_region"),  # has provenance
        ],
    )
    return LogicalModel(entities=[entity])


@pytest.fixture
def _lineage_profiles() -> SourceProfileReport:
    def _col(name: str, dtype: str = "TEXT") -> ColumnProfile:
        return ColumnProfile(name=name, data_type=dtype, declared_nullable=True,
                             total=100, null_count=0, distinct_count=100)
    return SourceProfileReport(
        system_name="crm",
        tables=[TableProfile(table="customer", row_count=100, sampled=False,
                             columns=[_col("cust_id"), _col("cust_full_nm"),
                                      _col("cust_region")])],
    )


class TestNeedsLineageResolution:
    def test_key_column_is_not_ambiguous(self):
        assert not needs_lineage_resolution(
            LogicalColumn(name="x_sk", data_type="bigint", key="surrogate")
        )

    def test_column_with_provenance_is_not_ambiguous(self):
        assert not needs_lineage_resolution(
            LogicalColumn(name="region", data_type="string",
                          description="From crm.cust_region")
        )

    def test_plain_column_is_ambiguous(self, _ambiguous_col):
        assert needs_lineage_resolution(_ambiguous_col)


class TestRenderLineagePrompt:
    def test_prompt_lists_entity_candidates_and_targets(self):
        prompt = render_lineage_prompt(
            "d_customer",
            [LogicalColumn(name="customer_name", data_type="string")],
            [("cust_full_nm", "TEXT"), ("cust_id", "TEXT")],
        )
        assert "d_customer" in prompt
        assert "cust_full_nm" in prompt and "cust_id" in prompt
        assert "customer_name" in prompt


class TestParseLineage:
    def test_valid_pick_kept(self):
        raw = json.dumps({"customer_name": "cust_full_nm"})
        assert parse_lineage(raw, {"cust_full_nm", "cust_id"}) == {
            "customer_name": "cust_full_nm"
        }

    def test_invented_column_dropped(self):
        # model hallucinates a source column not in the profiled schema
        raw = json.dumps({"customer_name": "made_up_col"})
        assert parse_lineage(raw, {"cust_full_nm"}) == {}

    def test_garbage_returns_empty(self):
        assert parse_lineage("nope", {"cust_full_nm"}) == {}
        assert parse_lineage("", {"cust_full_nm"}) == {}

    def test_nonstring_values_dropped(self):
        raw = json.dumps({"customer_name": 7})
        assert parse_lineage(raw, {"cust_full_nm"}) == {}


class TestRenderUsesOverrides:
    def test_override_replaces_name_guess(self, _lineage_model, catalog):
        overrides = {"d_customer": {"customer_name": "cust_full_nm"}}
        files = {mf.entity_id: mf for mf in render_all(_lineage_model, catalog, overrides)}
        content = files["d_customer"].content
        assert "cust_full_nm" in content  # override used
        # provenance + keys still deterministic
        assert "cust_region" in content

    def test_no_override_falls_back_to_name_guess(self, _lineage_model, catalog):
        files = {mf.entity_id: mf for mf in render_all(_lineage_model, catalog)}
        assert "customer_name" in files["d_customer"].content


@pytest.mark.asyncio
class TestResolveLineageAgent:
    @pytest.fixture
    def agent(self, mock_runtime) -> SourceToTargetMapper:
        return SourceToTargetMapper(mock_runtime)

    async def test_resolves_ambiguous_against_schema(
        self, agent, mock_runtime, _lineage_model, _lineage_profiles
    ):
        mock_runtime.call_model.return_value = {
            "content": json.dumps({"customer_name": "cust_full_nm"})
        }
        overrides = await agent.resolve_lineage(_lineage_model, _lineage_profiles)
        assert overrides == {"d_customer": {"customer_name": "cust_full_nm"}}

    async def test_invented_lineage_is_rejected(
        self, agent, mock_runtime, _lineage_model, _lineage_profiles
    ):
        mock_runtime.call_model.return_value = {
            "content": json.dumps({"customer_name": "totally_made_up"})
        }
        overrides = await agent.resolve_lineage(_lineage_model, _lineage_profiles)
        assert overrides == {}  # not a real column → dropped, deterministic guess stands

    async def test_no_profiles_skips_model(self, agent, mock_runtime, _lineage_model):
        overrides = await agent.resolve_lineage(_lineage_model, None)
        assert overrides == {}
        mock_runtime.call_model.assert_not_called()

    async def test_degrades_when_model_raises(
        self, agent, mock_runtime, _lineage_model, _lineage_profiles
    ):
        mock_runtime.call_model.side_effect = RuntimeError("backend down")
        overrides = await agent.resolve_lineage(_lineage_model, _lineage_profiles)
        assert overrides == {}

    async def test_execute_does_not_resolve_by_default(
        self, agent, mock_runtime, _lineage_model, catalog
    ):
        ctx = AgentContext(
            workflow_id="wf",
            artifacts={"logical_model": _lineage_model, "catalog": catalog},
        )
        await agent.execute("map", ctx)
        mock_runtime.call_model.assert_not_called()


# --------------------------------------------------------------------------- #
# Data-type inference (Modeller)
# --------------------------------------------------------------------------- #


@pytest.fixture
def _type_model() -> LogicalModel:
    entity = LogicalEntity(
        id="d_order",
        kind="dimension",
        grain="one row per order",
        columns=[
            LogicalColumn(name="OrderID", data_type="string", key="surrogate"),  # key
            LogicalColumn(name="OrderDate", data_type="string",
                          description="From orders.order_date"),  # string default
            LogicalColumn(name="Notes", data_type="string",
                          description="From orders.notes"),  # genuinely text
            LogicalColumn(name="Quantity", data_type="bigint"),  # already typed
        ],
    )
    return LogicalModel(entities=[entity])


class TestStringDefaultColumns:
    def test_only_nonkey_string_columns(self, _type_model):
        cands = string_default_columns(_type_model)
        names = {c.name for c in cands["d_order"]}
        assert names == {"OrderDate", "Notes"}  # not the surrogate key, not Quantity


class TestRenderTypePrompt:
    def test_lists_columns(self, _type_model):
        cols = string_default_columns(_type_model)["d_order"]
        prompt = render_type_prompt("d_order", cols)
        assert "d_order" in prompt and "OrderDate" in prompt and "Notes" in prompt


class TestParseTypes:
    def test_allowed_types_kept(self):
        raw = json.dumps({"OrderDate": "date", "Notes": "string"})
        assert parse_types(raw) == {"OrderDate": "date", "Notes": "string"}

    def test_invented_type_dropped(self):
        raw = json.dumps({"OrderDate": "datetime64", "Amount": "money"})
        assert parse_types(raw) == {}  # neither is in the allowed vocabulary

    def test_garbage_returns_empty(self):
        assert parse_types("no json") == {}
        assert parse_types("") == {}


class TestApplyTypes:
    def test_refines_only_string_nonkey(self, _type_model):
        refined = {"d_order": {"OrderDate": "date", "Notes": "string",
                               "OrderID": "date", "Quantity": "date"}}
        out = apply_types(_type_model, refined)
        by_name = {c.name: c for c in out.entities[0].columns}
        assert by_name["OrderDate"].data_type == "date"      # refined
        assert by_name["Notes"].data_type == "string"        # kept as text
        assert by_name["OrderID"].data_type == "string"      # key untouched
        assert by_name["Quantity"].data_type == "bigint"     # already-typed untouched

    def test_empty_refined_is_identity(self, _type_model):
        assert apply_types(_type_model, {}) == _type_model

    def test_disallowed_type_not_applied(self, _type_model):
        out = apply_types(_type_model, {"d_order": {"OrderDate": "money"}})
        by_name = {c.name: c for c in out.entities[0].columns}
        assert by_name["OrderDate"].data_type == "string"  # invalid type ignored


@pytest.mark.asyncio
class TestRefineTypesAgent:
    @pytest.fixture
    def agent(self, mock_runtime) -> Modeller:
        return Modeller(mock_runtime)

    async def test_refines_string_defaults(self, agent, mock_runtime, _type_model):
        mock_runtime.call_model.return_value = {
            "content": json.dumps({"OrderDate": "date", "Notes": "string"})
        }
        out = await agent.refine_types(_type_model)
        by_name = {c.name: c for c in out.entities[0].columns}
        assert by_name["OrderDate"].data_type == "date"
        assert by_name["OrderID"].data_type == "string"  # key preserved

    async def test_degrades_when_model_raises(self, agent, mock_runtime, _type_model):
        mock_runtime.call_model.side_effect = RuntimeError("down")
        out = await agent.refine_types(_type_model)
        assert out == _type_model

    async def test_no_string_columns_skips_model(self, agent, mock_runtime):
        typed = LogicalModel(entities=[LogicalEntity(
            id="d_x", kind="dimension", grain="g",
            columns=[LogicalColumn(name="X_SK", data_type="string", key="surrogate")],
        )])
        out = await agent.refine_types(typed)
        assert out == typed
        mock_runtime.call_model.assert_not_called()

    async def test_execute_does_not_refine_by_default(
        self, agent, mock_runtime, catalog, meridian_profiles
    ):
        ctx = AgentContext(
            workflow_id="wf",
            artifacts={"catalog": catalog, "profiles": meridian_profiles},
        )
        await agent.execute("model", ctx)
        mock_runtime.call_model.assert_not_called()


# --------------------------------------------------------------------------- #
# Design join-key resolution (residual FKs the schema check couldn't confirm)
# --------------------------------------------------------------------------- #


class TestParseJoinResolution:
    def test_valid_pick_kept(self):
        raw = json.dumps({"FK_DateID": "order_datetime"})
        assert parse_join_resolution(raw, {"order_datetime", "store_id"}) == {
            "FK_DateID": "order_datetime"
        }

    def test_invented_column_dropped(self):
        raw = json.dumps({"FK_DateID": "made_up_col"})
        assert parse_join_resolution(raw, {"order_datetime"}) == {}

    def test_garbage_returns_empty(self):
        assert parse_join_resolution("nope", {"x"}) == {}
        assert parse_join_resolution("", {"x"}) == {}


class TestRenderJoinPrompt:
    def test_lists_fks_and_candidates(self):
        prompt = render_join_prompt(
            "f_sales_line",
            [("FK_DateID", "d_date")],
            [("order_datetime", "TEXT"), ("store_id", "TEXT")],
        )
        assert "f_sales_line" in prompt
        assert "FK_DateID" in prompt and "d_date" in prompt
        assert "order_datetime" in prompt


class TestNaturalKeyJudgementContract:
    def test_parser_keeps_only_profiled_column(self):
        raw = json.dumps({"natural_key": "order_line_id"})
        assert parse_natural_key_resolution(raw, {"order_line_id"}) == "order_line_id"
        assert parse_natural_key_resolution(raw, {"order_id"}) is None

    def test_prompt_carries_uniqueness_evidence(self):
        prompt = render_natural_key_prompt(
            "pos_order_line", [("order_line_id", "TEXT", 645, 645, 0)])
        assert "pos_order_line" in prompt
        assert "order_line_id : TEXT : 645 : 645 : 0" in prompt


@pytest.mark.asyncio
class TestResolveDesignJoins:
    @pytest.fixture
    def agent(self, mock_runtime) -> SourceToTargetMapper:
        return SourceToTargetMapper(mock_runtime)

    @pytest.fixture
    def _design_and_profiles(self, catalog, meridian_profiles):
        from data_platform_agents.modelling.design import (
            build_transformation_design,
            verify_design_against_schema,
        )
        from data_platform_agents.modelling.logical import build_logical_model
        model = build_logical_model(catalog, meridian_profiles)
        design = build_transformation_design(catalog, model, meridian_profiles)
        verified, _ = verify_design_against_schema(design, meridian_profiles)
        return verified, meridian_profiles

    async def test_resolves_inferred_fk_against_schema(
        self, agent, mock_runtime, _design_and_profiles
    ):
        design, profiles = _design_and_profiles
        # find a still-inferred FK and a real column to map it to
        cols = {c.name for r in ([profiles] if not isinstance(profiles, list) else profiles)
                for t in r.tables for c in t.columns}
        inferred = [(g.entity_id, fk) for g in design.gold
                    for fk in g.fk_resolutions if fk.inferred]
        if not inferred:
            pytest.skip("no inferred FK in this fixture")
        _, fk = inferred[0]
        target_col = sorted(cols)[0]
        mock_runtime.call_model.return_value = {
            "content": json.dumps({fk.fk_column: target_col})
        }
        out = await agent.resolve_design_joins(design, profiles)
        # the FK is now resolved to a real profiled column
        resolved = [f for g in out.gold for f in g.fk_resolutions
                    if f.fk_column == fk.fk_column and not f.inferred]
        assert resolved and resolved[0].fact_key == target_col

    async def test_invented_pick_leaves_inferred(
        self, agent, mock_runtime, _design_and_profiles
    ):
        design, profiles = _design_and_profiles
        mock_runtime.call_model.return_value = {
            "content": json.dumps({"FK_DateID": "totally_made_up_column"})
        }
        out = await agent.resolve_design_joins(design, profiles)
        # nothing invented gets applied — any still-inferred FK stays inferred
        for g in out.gold:
            for fk in g.fk_resolutions:
                if fk.fact_key == "totally_made_up_column":
                    raise AssertionError("invented column was applied")

    async def test_degrades_when_model_raises(
        self, agent, mock_runtime, _design_and_profiles
    ):
        design, profiles = _design_and_profiles
        mock_runtime.call_model.side_effect = RuntimeError("down")
        out = await agent.resolve_design_joins(design, profiles)
        assert out == design  # unchanged

    async def test_no_profiles_is_noop(self, agent, mock_runtime, _design_and_profiles):
        design, _ = _design_and_profiles
        out = await agent.resolve_design_joins(design, None)
        assert out == design
        mock_runtime.call_model.assert_not_called()
