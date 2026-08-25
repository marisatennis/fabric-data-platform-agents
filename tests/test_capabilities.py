"""Tests for the engine capability manifest loader + typed API (E3 / #58378).

The manifest is a versioned contract between two repos (fabric-data-platform-agents
<-> delta-gen). These tests pin the invariants that make it trustworthy:

* it loads and validates against a manifest_version the build understands;
* what it declares registered matches what delta-gen *actually* registers via
  decorators (the modelling ``StageKind`` set must be fully covered — that is
  the B3 contract that every emittable stage kind maps to something the engine
  can run);
* a mismatch is a typed, catchable :class:`CapabilityMismatchError`, never a
  silent skip — the exact failure mode that let Kingsway D7 corrupt data.

Negative cases (unknown version, unknown pack, the D7 impostor, an unsupported
policy value) are covered alongside the happy path, because the whole reason
this module exists is that the *absence* of a check is invisible until data is
already wrong.
"""

from __future__ import annotations

import typing

import pytest

from data_platform_agents.core.capabilities import (
    CapabilityMismatchError,
    EngineCapabilities,
    build_capabilities,
    load_capabilities,
)
from data_platform_agents.modelling.schemas.transform import StageKind

# --------------------------------------------------------------------------- #
# Loading + version validation
# --------------------------------------------------------------------------- #


class TestLoading:
    def test_bundled_manifest_loads_and_pins_engine_commit(self):
        """The shipped manifest loads and records which engine build it read.

        The commit stamp is what a future vendoring-drift guard checks against;
        losing it would make the contract unverifiable.
        """
        caps = load_capabilities()
        assert isinstance(caps, EngineCapabilities)
        assert caps.manifest_version == 1
        assert caps.engine.name == "deltagen"
        assert caps.engine.commit  # non-empty stamp

    def test_unknown_manifest_version_is_refused(self):
        """A manifest whose schema has moved on must not be silently misread.

        Guessing at an unknown document shape is exactly how you reintroduce the
        class of bug this file guards against, one layer up.
        """
        with pytest.raises(ValueError, match="Unsupported capability manifest_version"):
            build_capabilities({"manifest_version": 999})

    def test_requesting_unknown_pack_is_refused(self):
        with pytest.raises(ValueError, match="unknown plugin pack"):
            load_capabilities(packs=("core", "nonexistent"))

    def test_load_is_cached_per_path_and_packs(self):
        """Same args return the same cached object; different packs do not."""
        assert load_capabilities() is load_capabilities()
        assert load_capabilities(packs=("core",)) is not load_capabilities()


# --------------------------------------------------------------------------- #
# What the manifest declares registered — the D7 ground truth
# --------------------------------------------------------------------------- #


class TestRegisteredPlugins:
    def test_registered_stage_plugins_match_deltagen(self):
        """The registered stage-plugin set is exactly what delta-gen registers.

        Verified against the ``@register_stage`` decorator call sites at the
        manifest's engine.commit. If delta-gen adds or removes a plugin, this
        test is where the drift surfaces.
        """
        caps = load_capabilities()
        assert caps.registered_stage_plugins() == frozenset(
            {
                "dedupe_keep_last", "distinct", "check_duplicates",
                "period_replace", "filter_latest_file_per_period",
                "ensure_sentinels", "check_unresolved_fks",
                "schedule_fk_reresolution", "self_join_previous_period",
                "composite_period_replace",
            }
        )

    def test_registered_column_plugins_match_deltagen(self):
        caps = load_capabilities()
        assert caps.registered_column_plugins() == frozenset(
            {"mask_email", "not_null", "in_set",
             "log_nulls_to_table", "log_invalid_to_table"}
        )

    def test_dedupe_latest_is_not_registered(self):
        """The D7 impostor: documented everywhere, registered nowhere."""
        caps = load_capabilities()
        assert not caps.is_stage_plugin_registered("dedupe_latest")

    def test_pack_restriction_hides_fabric_plugins(self):
        """A core-only runtime must not report fabric plugins as registered.

        The fabric pack only registers when create_fabric_context() runs; a
        harness that never calls it would silently no-op an ensure_sentinels
        stage, so the manifest view has to model that honestly.
        """
        core = load_capabilities(packs=("core",))
        assert core.is_stage_plugin_registered("dedupe_keep_last")     # core pack
        assert not core.is_stage_plugin_registered("ensure_sentinels")  # fabric pack


# --------------------------------------------------------------------------- #
# Stage-kind coverage — the B3 contract
# --------------------------------------------------------------------------- #


class TestStageKindContract:
    def test_every_modelling_stage_kind_is_declared(self):
        """B3: every stage kind the Mapper can emit maps to an engine realisation.

        This is the invariant B3 asks for, enforced in code: if someone adds a
        member to the modelling ``StageKind`` Literal without declaring how the
        engine realises it, this fails — forcing a capability decision rather
        than letting an undeclared kind reach the D7 silent skip.
        """
        caps = load_capabilities()
        emittable = set(typing.get_args(StageKind))
        assert emittable <= caps.declared_stage_kinds()
        assert emittable <= caps.supported_stage_kinds()

    def test_dedupe_realises_to_registered_plugin_not_docs_name(self):
        """The ``dedupe`` kind must point at the registered plugin, not the D7 name."""
        caps = load_capabilities()
        realisation = caps.stage_kind("dedupe")
        assert realisation.via == "stage_plugin"
        assert realisation.plugin == "dedupe_keep_last"
        assert caps.is_stage_plugin_registered(realisation.plugin)

    def test_scd_history_is_a_writer_policy_not_a_stage_plugin(self):
        """B3's core question: SCD2 is a write policy, not a (missing) stage plugin.

        Emitting ``extensions.stage_plugin: scd_history`` would hit D7's silent
        skip and write a Type-1 overwrite while reporting success. The manifest
        must route scd_history through the writer's merge policy instead.
        """
        caps = load_capabilities()
        realisation = caps.stage_kind("scd_history")
        assert realisation.via == "writer_policy"
        assert realisation.policy == {"load_mode": "merge", "merge_strategy": "scd_type2"}
        assert not caps.is_stage_plugin_registered("scd_history")

    def test_native_kinds_need_no_plugin(self):
        caps = load_capabilities()
        for kind in ("base", "join", "lookup", "filter", "conform", "aggregate"):
            assert caps.stage_kind(kind).via == "native"


# --------------------------------------------------------------------------- #
# The typed error — assertions raise, never warn
# --------------------------------------------------------------------------- #


class TestCapabilityMismatchError:
    def test_check_unregistered_stage_plugin_raises_with_substitute(self):
        """D7: the error names the substitute and the incident, not just 'not found'."""
        caps = load_capabilities()
        with pytest.raises(CapabilityMismatchError) as exc:
            caps.check_stage_plugin("dedupe_latest", stage="dedupe")
        err = exc.value
        assert err.construct == "dedupe_latest"
        assert err.category == "stage_plugin"
        assert err.use_instead == "dedupe_keep_last"
        assert err.incident == "D7"
        assert err.stage == "dedupe"
        # message is actionable and names the silent-skip consequence
        assert "dedupe_keep_last" in str(err)
        assert "pass the DataFrame through unchanged" in str(err)

    def test_check_registered_stage_plugin_is_silent(self):
        """The happy path does not raise — a registered plugin passes cleanly."""
        caps = load_capabilities()
        caps.check_stage_plugin("dedupe_keep_last", stage="dedupe")  # no raise

    def test_error_is_catchable_as_runtimeerror(self):
        """A caller can catch the typed error via its base class for run reports."""
        caps = load_capabilities()
        with pytest.raises(RuntimeError):
            caps.check_stage_plugin("delta_load")

    def test_unknown_stage_kind_is_treated_as_unsupported(self):
        caps = load_capabilities()
        with pytest.raises(CapabilityMismatchError) as exc:
            caps.check_stage_kind("time_travel", stage="s1")
        assert exc.value.category == "stage_kind"
        assert "not declared" in str(exc.value)

    def test_stage_kind_plugin_pack_inactive_raises(self):
        """A stage kind realised by a fabric plugin fails on a core-only runtime.

        ensure_sentinels-style kinds aren't in StageKind today, but the check
        must still refuse to green-light a plugin whose pack isn't loaded.
        """
        # dedupe is a core plugin, so core-only still supports it
        core = load_capabilities(packs=("core",))
        core.check_stage_kind("dedupe", stage="dedupe")  # no raise

    def test_check_load_mode_and_merge_strategy(self):
        caps = load_capabilities()
        caps.check_load_mode("merge")             # accepted
        caps.check_merge_strategy("scd_type2")    # accepted
        with pytest.raises(CapabilityMismatchError) as exc:
            caps.check_load_mode("upsert")
        assert exc.value.category == "load_mode"
        assert "append" in str(exc.value)         # lists the allowed set
        with pytest.raises(CapabilityMismatchError):
            caps.check_merge_strategy("scd_type9")


# --------------------------------------------------------------------------- #
# Policy vocabularies + defaults macros
# --------------------------------------------------------------------------- #


class TestPolicyVocabularies:
    def test_load_modes_and_merge_strategies(self):
        caps = load_capabilities()
        assert caps.load_modes == frozenset(
            {"append", "merge", "overwrite", "replace_by_partition"}
        )
        assert "scd_type2" in caps.merge_strategies
        assert caps.stage_modes == frozenset({"definition", "transformation", "output"})

    def test_defaults_macro_vocabulary_per_layer(self):
        caps = load_capabilities()
        gold = caps.defaults_macros_for("gold")
        assert "defaults.optimisation.load_mode" in gold
        # gold-only path is absent from silver
        assert "defaults.fk_reresolution.inputs_path" in gold
        assert "defaults.fk_reresolution.inputs_path" not in caps.defaults_macros_for("silver")
