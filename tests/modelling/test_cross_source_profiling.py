"""Cross-source referential profiling (#58353 / B1).

Referential checks used to see only the tables inside a single connector, so a
foreign key pointing at an entity list held in *another* source system was
structurally undetectable. Two of the Kingsway fixture's most business-critical
planted defects are exactly this shape (phantom SKUs sold against a product
master that purged them; a store trading in POS that the property store list
never listed). These tests pin the behaviour that makes those detectable:
``profile_source`` accepting multi-connector hint sets and resolving each hint's
target through the related connectors.
"""

from __future__ import annotations

import pytest

from data_platform_agents.modelling.profiling import profile_source
from data_platform_agents.modelling.profiling.profiler import ForeignKeyHint


class TestForeignKeyHintCoercion:
    """The hint type must stay back-compatible with the pre-#58353 4-tuple.

    Existing callers, tests, and the runner pass bare 4-tuples; breaking that
    would be a silent regression across the whole modelling suite.
    """

    def test_four_tuple_defaults_both_sources_to_none(self):
        hint = ForeignKeyHint.coerce(("order_lines", "sku", "products", "sku"))
        assert hint.from_source is None and hint.to_source is None

    def test_six_tuple_carries_the_source_systems(self):
        hint = ForeignKeyHint.coerce(
            ("order_lines", "sku", "products", "sku", "pos", "product_master")
        )
        assert hint.from_source == "pos"
        assert hint.to_source == "product_master"

    def test_mapping_form_is_accepted(self):
        hint = ForeignKeyHint.coerce(
            {
                "from_table": "orders",
                "from_column": "store_id",
                "to_table": "stores",
                "to_column": "store_id",
                "to_source": "store_master",
            }
        )
        assert hint.to_table == "stores" and hint.to_source == "store_master"

    def test_a_passthrough_hint_is_returned_unchanged(self):
        hint = ForeignKeyHint("a", "b", "c", "d")
        assert ForeignKeyHint.coerce(hint) is hint

    def test_wrong_arity_is_rejected_loudly(self):
        # A 3-tuple is almost certainly a mistake; failing fast beats silently
        # dropping a referential check the engagement expected to run.
        with pytest.raises(ValueError):
            ForeignKeyHint.coerce(("order_lines", "sku", "products"))


class TestCrossSourceOrphanDetection:
    """The core B1 invariant: orphans that cross a connector boundary are found."""

    def test_orphan_sku_across_pos_and_product_master(
        self, pos_source, product_master_source, store_master_source
    ):
        """order_lines sells SKU-9998/9999 which the product master does not list.

        This is the DQ-003 shape — the whole reason B1 exists. Without related
        connectors the ``to`` side (products) is in a different database and the
        gap cannot be computed at all.
        """
        report = profile_source(
            pos_source,
            foreign_key_hints=[
                ("order_lines", "sku", "products", "sku", "pos", "product_master"),
            ],
            related_connectors=[product_master_source, store_master_source],
        )
        gap = next(
            g for g in report.referential_gaps if g.from_column == "sku"
        )
        assert gap.is_cross_source
        assert gap.from_source == "pos" and gap.to_source == "product_master"
        assert gap.orphan_count == 2  # SKU-9998, SKU-9999 (rows)
        assert gap.distinct_orphan_keys == 2
        assert set(gap.orphan_values) == {"SKU-9998", "SKU-9999"}

    def test_orphan_store_across_pos_and_store_master(
        self, pos_source, product_master_source, store_master_source
    ):
        """ST-0011 trades in POS but is absent from the property store list (DQ-004).

        A single missing key by row count, but it is the whole store — the kind
        of gap that quietly breaks a conformed dimension.
        """
        report = profile_source(
            pos_source,
            foreign_key_hints=[
                ("orders", "store_id", "stores", "store_id", "pos", "store_master"),
            ],
            related_connectors={"store_master": store_master_source},
        )
        gap = next(g for g in report.referential_gaps if g.to_table == "stores")
        assert gap.is_cross_source
        assert gap.orphan_values == ["ST-0011"]
        assert gap.distinct_orphan_keys == 1

    def test_clean_cross_source_reference_reports_no_orphans(
        self, product_master_source
    ):
        """A within-source FK where every child key resolves must stay silent.

        products.category_id all resolve to categories — a detector that
        invented an orphan here would be worse than one that missed a real gap.
        """
        report = profile_source(
            product_master_source,
            foreign_key_hints=[
                ("products", "category_id", "categories", "category_id"),
            ],
        )
        gap = report.referential_gaps[0]
        assert gap.orphan_count == 0
        assert gap.is_cross_source is False  # both sides same source


class TestHintOwnershipFiltering:
    """One engagement-wide hint set is handed to every source's profile run.

    Each run must act only on the hints whose ``from`` side it owns, so the same
    list can be reused without a source computing a gap it has no data for.
    """

    def test_a_run_ignores_hints_whose_from_side_is_another_source(
        self, product_master_source, pos_source, store_master_source
    ):
        """Profiling product_master with a pos-owned hint yields no orphan gap.

        The hint's from-table (order_lines) is not in product_master; the run
        must skip it rather than mis-attribute the orphan to product_master.
        """
        report = profile_source(
            product_master_source,
            foreign_key_hints=[
                ("order_lines", "sku", "products", "sku", "pos", "product_master"),
            ],
            related_connectors=[pos_source, store_master_source],
        )
        assert all(g.from_table != "order_lines" for g in report.referential_gaps)

    def test_a_run_records_keys_other_systems_point_at_its_tables(
        self, product_master_source, pos_source
    ):
        """product_master learns products.sku is a key POS joins to.

        This is what lets the duplicate-natural-key detector know products.sku
        is load-bearing even though the join originates in another system.
        """
        report = profile_source(
            product_master_source,
            foreign_key_hints=[
                ("order_lines", "sku", "products", "sku", "pos", "product_master"),
            ],
            related_connectors=[pos_source],
        )
        assert ("products", "sku") in report.declared_key_columns

    def test_related_connector_passed_as_self_is_ignored(
        self, product_master_source
    ):
        """Handing a source its own connector as a 'related' one is harmless.

        Callers reuse one all-connectors collection for every run; the source
        under profile appearing in it must not double-count or error.
        """
        report = profile_source(
            product_master_source,
            foreign_key_hints=[
                ("products", "category_id", "categories", "category_id"),
            ],
            related_connectors={"product_master": product_master_source},
        )
        assert report.referential_gaps[0].orphan_count == 0


class TestUnresolvableTargetIsSkipped:
    """A hint whose target cannot be resolved must be dropped, not crash.

    Missing a related connector is an operator mistake; profiling should still
    return the checks it *can* run rather than failing the whole source.
    """

    def test_missing_related_connector_drops_only_that_hint(self, pos_source):
        report = profile_source(
            pos_source,
            foreign_key_hints=[
                # products lives in a source we did NOT pass — unresolvable.
                ("order_lines", "sku", "products", "sku", "pos", "product_master"),
            ],
            related_connectors=None,
        )
        assert report.referential_gaps == []
