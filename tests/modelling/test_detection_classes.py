"""New deterministic detection classes (#58354 / B2).

Before B2 only high-null-rate columns raised a finding, so four of the Kingsway
fixture's seven planted defects were silent. These tests pin the three added
detectors — duplicate natural keys, domain/range violations, and clustered
low-rate nulls — at both levels: the profiler-computed measures they rest on,
and the finding derivation on top.

The guiding rule (repo convention): a detector that fires on clean data is
worse than one that misses. Every detector here is tested against the decoy the
Kingsway fixture deliberately plants next to the real defect — distributed
negative quantities (legitimate returns), a genuine stockout zero, a repeated
*attribute* column — and must stay silent on all of them.
"""

from __future__ import annotations

import pytest

from data_platform_agents.modelling.findings import (
    MIN_CLUSTER_HIT_SHARE,
    MIN_CLUSTER_LIFT,
    _significant_cluster,
    derive_quality_findings,
)
from data_platform_agents.modelling.profiling import profile_source
from data_platform_agents.modelling.profiling.profiler import ValueCluster

# Hints that declare the retail sources' cross-source keys, so declared-key
# detection (duplicate NK) has something to key off.
_SKU_KEY = ("order_lines", "sku", "products", "sku", "pos", "product_master")


def _findings(report, retail_source, **kwargs):
    return derive_quality_findings(report, retail_source, **kwargs)


def _issues(findings) -> str:
    return " || ".join(f.issue for f in findings)


# --------------------------------------------------------------------------
# Duplicate natural keys (DQ-002)
# --------------------------------------------------------------------------


class TestDuplicateKeyMeasures:
    """The profiler must quantify repetition so a finding can cite the fan-out."""

    def test_excess_rows_equal_the_join_fanout(self, product_master_source):
        """products.sku repeats one value once — 1 excess row over 4 distinct keys.

        ``duplicate_row_count`` is exactly the row fan-out a downstream join
        through the key would suffer, which is why it, not a raw dupe flag, is
        the number the finding reports.
        """
        report = profile_source(product_master_source)
        sku = report.table("products").column("sku")
        assert sku.distinct_count == 4
        assert sku.duplicate_value_count == 1
        assert sku.duplicate_row_count == 1
        assert sku.duplicate_examples == ["SKU-0002"]

    def test_unique_column_has_no_duplicates(self, store_master_source):
        """A genuinely unique key must report zero — the negative baseline."""
        report = profile_source(store_master_source)
        store_id = report.table("stores").column("store_id")
        assert store_id.is_candidate_key is True
        assert store_id.duplicate_row_count == 0
        assert store_id.duplicate_examples == []


class TestDuplicateKeyFinding:
    def test_duplicate_declared_key_raises_a_finding(
        self, product_master_source, pos_source, retail_source
    ):
        """A repeated value in a key other systems join to is a fan-out defect.

        products.sku is the target of the pos→product_master hint, so the run
        knows it is load-bearing and flags the stale re-import.
        """
        report = profile_source(
            product_master_source,
            foreign_key_hints=[_SKU_KEY],
            related_connectors=[pos_source],
        )
        findings = _findings(report, retail_source)
        dupes = [f for f in findings if "duplicate natural key" in f.issue]
        assert len(dupes) == 1
        assert "products.sku" in dupes[0].issue
        assert "SKU-0002" in dupes[0].issue
        assert dupes[0].severity == "high"

    def test_repeated_attribute_column_is_not_flagged(
        self, product_master_source, retail_source
    ):
        """Without a hint declaring it a key, a repeated column is left alone.

        products.sku repeats here too, but with no declared-key context it is
        indistinguishable from an ordinary attribute — flagging every repeated
        column would bury §4 in noise. The detector must require the key signal.
        """
        report = profile_source(product_master_source)  # no hints
        findings = _findings(report, retail_source)
        assert report.declared_key_columns == []
        assert not [f for f in findings if "duplicate natural key" in f.issue]


# --------------------------------------------------------------------------
# Value clustering — the shared engine for domain + clustered-null detection
# --------------------------------------------------------------------------


class TestValueClusterArithmetic:
    """The cluster measures decide every clustered finding; pin the maths."""

    def test_fully_clustered_group_has_unit_hit_share_and_lift_above_one(self):
        # 8 of 8 hits fall in a group that is a third of the rows → 3× lift.
        c = ValueCluster(
            column="store_id", value="ST-0006",
            group_rows=20, group_hits=8, total_rows=60, total_hits=8,
        )
        assert c.hit_share == pytest.approx(1.0)
        assert c.group_share == pytest.approx(1 / 3)
        assert c.lift == pytest.approx(3.0)
        assert c.within_group_rate == pytest.approx(0.4)

    def test_proportional_spread_has_lift_of_one(self):
        # Hits spread exactly in proportion to volume → no clustering signal.
        c = ValueCluster(
            column="region", value="London",
            group_rows=30, group_hits=5, total_rows=60, total_hits=10,
        )
        assert c.lift == pytest.approx(1.0)


class TestSignificanceGate:
    """`_significant_cluster` is where a distribution becomes (or isn't) a finding."""

    def _cluster(self, value, hit_share, lift):
        # Back out group_rows/hits that yield the wanted hit_share and lift.
        total_rows, total_hits = 1000, 100
        group_hits = round(hit_share * total_hits)
        group_share = hit_share / lift if lift else 0
        group_rows = round(group_share * total_rows)
        return ValueCluster(
            column="grp", value=value, group_rows=group_rows,
            group_hits=group_hits, total_rows=total_rows, total_hits=total_hits,
        )

    def test_concentrated_and_over_represented_cluster_is_significant(self):
        c = self._cluster("ST-0006", hit_share=0.9, lift=3.0)
        assert _significant_cluster([c]) is c

    def test_diffuse_top_value_is_not_significant(self):
        """High lift but a small hit-share is a diffuse signal, not a locus.

        This is the returns trap: one value is over-represented yet holds only a
        sliver of the hits. Requiring hit-share too is what rejects it.
        """
        c = self._cluster("x", hit_share=0.3, lift=5.0)
        assert _significant_cluster([c]) is None

    def test_numeric_locus_is_rejected_when_categorical_required(self):
        """A negative measure explained by another signed measure is not a defect.

        With ``categorical_locus_only`` a cluster whose explanatory value is a
        number (quantity = -1, i.e. a return) is refused, even at unit hit-share
        — the paired-sign convention, not a domain violation.
        """
        numeric = self._cluster(-1, hit_share=1.0, lift=4.0)
        assert _significant_cluster([numeric]) is numeric  # default: allowed
        assert (
            _significant_cluster([numeric], categorical_locus_only=True) is None
        )

    def test_thresholds_are_the_documented_constants(self):
        # Guard the calibration the fixture was tuned against.
        assert MIN_CLUSTER_HIT_SHARE == 0.7
        assert MIN_CLUSTER_LIFT == 2.0


# --------------------------------------------------------------------------
# Domain / range violations (DQ-005a)
# --------------------------------------------------------------------------


class TestNumericRangeMeasures:
    def test_negatives_and_range_are_measured(self, inventory_source):
        report = profile_source(inventory_source)
        qoh = report.table("stock_daily").column("qty_on_hand")
        assert qoh.negative_count == 8
        assert qoh.min_value == -3
        assert qoh.max_value == 25

    def test_string_column_has_no_numeric_range(self, store_master_source):
        report = profile_source(store_master_source)
        region = report.table("stores").column("region")
        assert region.min_value is None and region.max_value is None
        assert region.negative_count == 0


class TestDomainViolationFinding:
    def test_clustered_negative_stock_is_flagged(self, inventory_source, retail_source):
        """Negative qty_on_hand, every bad row at ST-0006 — a zero-floor defect.

        Concentrated on one store (a categorical entity), so it reads as a
        systematic source-process failure, not an estate-wide convention.
        """
        report = profile_source(inventory_source)
        findings = _findings(report, retail_source)
        dom = [f for f in findings if "domain/range violation" in f.issue]
        assert len(dom) == 1
        assert "stock_daily.qty_on_hand" in dom[0].issue
        assert "ST-0006" in dom[0].issue
        assert dom[0].severity == "high"

    def test_distributed_returns_are_not_flagged(self, pos_source, retail_source):
        """Negative line_total/quantity are returns spread across orders — legit.

        The only unit-hit-share cluster on line_total is quantity = -1, a
        numeric locus the detector refuses. Flagging this would corrupt net
        revenue by 'cleansing' genuine returns — a false positive worse than a
        miss, and exactly what the Kingsway fixture plants to catch a naive
        negative check.
        """
        report = profile_source(pos_source)
        findings = _findings(report, retail_source)
        assert not [f for f in findings if "domain/range violation" in f.issue]

    def test_below_minimum_hit_count_does_not_fire(self, retail_source):
        """A handful of clustered negatives is noise, not a systematic defect.

        Even a perfectly concentrated signal below MIN_CLUSTERED_HITS must stay
        silent so tiny tables don't spray findings.
        """
        import sqlite3

        from data_platform_agents.modelling.profiling import SqliteSourceConnector

        conn = sqlite3.connect(":memory:")
        conn.execute("CREATE TABLE t (grp TEXT, val INTEGER)")
        # 3 negatives (< 5), all in grp='A'.
        conn.executemany(
            "INSERT INTO t VALUES (?, ?)",
            [("A", -1), ("A", -1), ("A", -1), ("A", 5), ("B", 5), ("B", 6)],
        )
        conn.commit()
        report = profile_source(SqliteSourceConnector(conn, system_name="tiny"))
        findings = _findings(report, retail_source)
        assert not [f for f in findings if "domain/range violation" in f.issue]


# --------------------------------------------------------------------------
# Clustered low-rate nulls (DQ-005b)
# --------------------------------------------------------------------------


class TestClusteredNullFinding:
    def test_low_rate_but_clustered_null_is_flagged(
        self, inventory_source, retail_source
    ):
        """5 nulls in 60 rows (8%) — under the high-null threshold — but all on
        one snapshot day. A failed overnight job, not an optional column, so the
        high-null detector alone would miss it.
        """
        report = profile_source(inventory_source)
        findings = _findings(report, retail_source)
        clustered = [
            f for f in findings if "systematic completeness gap" in f.issue
        ]
        assert len(clustered) == 1
        assert "stock_daily.qty_on_hand" in clustered[0].issue
        assert "2026-06-21" in clustered[0].issue
        # It is a low rate, so it must NOT also raise a high-null finding.
        assert not [
            f for f in findings if "rows are null" in f.issue and "low rate" not in f.issue
        ]

    def test_scattered_nulls_are_not_flagged(self, retail_source):
        """Nulls spread evenly across groups are ordinary optionality, not a gap.

        Same null *rate* as the planted defect, but no locus — the detector must
        separate the two on distribution alone.
        """
        import sqlite3

        from data_platform_agents.modelling.profiling import SqliteSourceConnector

        conn = sqlite3.connect(":memory:")
        conn.execute("CREATE TABLE t (grp TEXT, val INTEGER)")
        rows = []
        # 8 nulls spread one-per-group across 8 groups → no concentration.
        for i in range(8):
            rows.append((f"G{i}", None))
        for i in range(8):
            rows.append((f"G{i}", 10))  # each group also has a non-null
        conn.executemany("INSERT INTO t VALUES (?, ?)", rows)
        conn.commit()
        report = profile_source(SqliteSourceConnector(conn, system_name="tiny"))
        findings = _findings(report, retail_source)
        assert not [
            f for f in findings if "systematic completeness gap" in f.issue
        ]

    def test_high_rate_null_uses_the_high_null_detector_not_the_clustered_one(
        self, retail_source
    ):
        """Above the threshold the ordinary high-null finding owns the column.

        The clustered detector fires *only below* the threshold, so a mostly-null
        column is reported once, by (2), not twice.
        """
        import sqlite3

        from data_platform_agents.modelling.profiling import SqliteSourceConnector

        conn = sqlite3.connect(":memory:")
        conn.execute("CREATE TABLE t (grp TEXT, val INTEGER)")
        # 9/10 null AND all nulls in grp='A' — clustered *and* high-rate.
        rows = [("A", None)] * 9 + [("A", 1)]
        conn.executemany("INSERT INTO t VALUES (?, ?)", rows)
        conn.commit()
        report = profile_source(SqliteSourceConnector(conn, system_name="tiny"))
        findings = _findings(report, retail_source)
        assert [f for f in findings if "rows are null" in f.issue and "low rate" not in f.issue]
        assert not [
            f for f in findings if "systematic completeness gap" in f.issue
        ]


# --------------------------------------------------------------------------
# Whole-source negative case
# --------------------------------------------------------------------------


class TestCleanSourceRaisesNothing:
    def test_clean_store_master_yields_no_findings(
        self, store_master_source, retail_source
    ):
        """A source with no defects must produce an empty §4 — the ultimate
        negative test that none of the five detectors is trigger-happy.
        """
        report = profile_source(store_master_source)
        assert _findings(report, retail_source) == []
