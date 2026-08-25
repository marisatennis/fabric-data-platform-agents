"""Tests for the modelling capability audit + doc annotation (B3 / #58355).

The Mapper designs in the modelling ``StageKind`` vocabulary; this bridge checks
that design against what the engine can run, marks anything unsupported *visibly
in the emitted doc*, and offers a fail-fast for callers that want to reject
rather than annotate. B3's acceptance criterion — "every stage kind the Mapper
can emit maps to a registered plugin, or is flagged unsupported in the doc" — is
what these tests pin.

The unsupported path is exercised with a hand-built capabilities view (a real
``StageKind`` value cannot be off-manifest, because the schema Literal and the
manifest are kept in lockstep by ``test_capabilities``), so we simulate a future
engine that has dropped a capability and confirm the audit + renderer react.
"""

from __future__ import annotations

import pytest

from data_platform_agents.core.capabilities import (
    CapabilityMismatchError,
    build_capabilities,
    load_capabilities,
)
from data_platform_agents.modelling.capability import (
    assert_design_supported,
    audit_design,
    audit_stage_chain,
)
from data_platform_agents.modelling.mapping import _stage_chain_lines
from data_platform_agents.modelling.schemas.transform import (
    GoldDesign,
    SilverDesign,
    TransformationDesign,
    TransformStage,
)


def _silver_with_scd() -> SilverDesign:
    return SilverDesign(
        silver_entity="SE-001", name="product", source_system="merlin",
        grain="one row per SKU",
        stage_chain=[
            TransformStage(name="base", kind="base", pseudocode="project + cast"),
            TransformStage(name="dedupe", kind="dedupe", pseudocode="keep latest",
                           natural_keys=["sku"]),
            TransformStage(name="history", kind="scd_history", pseudocode="SCD2 merge",
                           natural_keys=["sku"]),
        ],
    )


def _full_design() -> TransformationDesign:
    gold = GoldDesign(
        entity_id="f_sales", kind="fact", fact_type="transaction",
        stage_chain=[
            TransformStage(name="base", kind="base", pseudocode="project"),
            TransformStage(name="lookup_d_store", kind="lookup", pseudocode="resolve FK"),
        ],
    )
    return TransformationDesign(silver=[_silver_with_scd()], gold=[gold])


class TestAuditAgainstRealEngine:
    def test_real_design_is_fully_supported(self):
        """Every kind the deterministic designer emits is engine-realisable.

        If the design engine ever grows a stage the manifest cannot realise,
        this is where it surfaces — before a doc that silently no-ops ships.
        """
        assert audit_design(_full_design()) == []

    def test_assert_design_supported_does_not_raise_on_clean_design(self):
        assert_design_supported(_full_design())  # no raise


class TestAuditDetectsUnsupported:
    @pytest.fixture
    def caps_without_scd(self):
        """A capabilities view where scd_history has lost its realisation.

        Simulates an engine build that dropped SCD2 support — the manifest would
        mark the kind ``unsupported`` and the audit must react.
        """
        base = load_capabilities()
        doc = {
            "manifest_version": 1,
            "engine": {"name": "deltagen", "commit": "test"},
            "packs": [{"name": "core"}, {"name": "fabric"}],
            "stage_plugins": [
                {"name": n, "pack": "core", "evidence": "x"}
                for n in base.registered_stage_plugins()
            ],
            "stage_kinds": {
                "base": {"via": "native"},
                "dedupe": {"via": "stage_plugin", "plugin": "dedupe_keep_last"},
                "lookup": {"via": "native"},
                "scd_history": {"via": "unsupported",
                                "detail": "SCD2 dropped in this engine build."},
            },
        }
        return build_capabilities(doc)

    def test_audit_flags_the_unsupported_stage(self, caps_without_scd):
        problems = audit_stage_chain(
            "product", _silver_with_scd().stage_chain, caps_without_scd
        )
        assert [p.kind for p in problems] == ["scd_history"]
        assert problems[0].stage == "history"
        assert "SCD2 dropped" in str(problems[0].error)

    def test_assert_design_supported_raises_on_unsupported(self, caps_without_scd):
        with pytest.raises(CapabilityMismatchError) as exc:
            assert_design_supported(_full_design(), caps_without_scd)
        assert exc.value.construct == "scd_history"


class TestDocAnnotation:
    def test_stage_chain_tags_registered_plugin_and_write_policy(self):
        """The Stage Chain makes the realisation contract visible in the doc.

        A reader (or the ConfigGenerator) sees ``dedupe`` is the *registered*
        plugin and ``scd_history`` is a *write policy* — closing the path that
        let ``extensions.stage_plugin: scd_history`` reach the D7 silent skip.
        """
        lines = "\n".join(_stage_chain_lines(_silver_with_scd()))
        assert "stage_plugin → `dedupe_keep_last`" in lines
        assert "writer policy: load_mode=merge, merge_strategy=scd_type2" in lines
        # the original stage identity is still rendered (backward-compatible doc)
        assert "`history` (scd_history)" in lines

    def test_unsupported_stage_gets_a_loud_marker(self):
        doc = {
            "manifest_version": 1,
            "engine": {"name": "deltagen", "commit": "test"},
            "packs": [{"name": "core"}],
            "stage_plugins": [],
            "stage_kinds": {
                "base": {"via": "native"},
                "dedupe": {"via": "unsupported"},
                "scd_history": {"via": "unsupported"},
            },
        }
        caps = build_capabilities(doc)
        lines = "\n".join(_stage_chain_lines(_silver_with_scd(), caps))
        assert "⚠ UNSUPPORTED" in lines
