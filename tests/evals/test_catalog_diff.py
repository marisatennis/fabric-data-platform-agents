"""Tests for the golden catalogue diff (#55693)."""

from __future__ import annotations

from data_platform_agents.evals import diff_catalogs, render_diff


def _section(diff, name):
    return next(s for s in diff.sections if s.section == name)


class TestIdentical:
    def test_identical_catalogue_passes(self, golden):
        diff = diff_catalogs(golden, golden)
        assert diff.ok
        assert diff.counts() == {
            "missing": 0, "extra": 0, "changed": 0,
            "matched": diff.counts()["matched"],
        }
        assert "PASS" in render_diff(diff)


class TestDetectsDifferences:
    def test_missing_source(self, golden):
        actual = golden.model_copy(update={"sources": golden.sources[:2]})  # drop S-003
        diff = diff_catalogs(actual, golden)
        assert not diff.ok
        assert _section(diff, "sources").missing == ["S-003"]

    def test_extra_dimension(self, golden):
        from data_platform_agents.discovery.schemas import Dimension
        extra = Dimension(id="D-999", name="d_ghost", grain="one row per ghost",
                          data_owner=golden.dimensions[0].data_owner)
        actual = golden.model_copy(update={"dimensions": [*golden.dimensions, extra]})
        diff = diff_catalogs(actual, golden)
        assert _section(diff, "dimensions").extra == ["D-999"]

    def test_changed_fact_grain_and_dims(self, golden):
        bad_fact = golden.facts[0].model_copy(update={
            "grain": "one row per order",  # wrong grain
            "conformed_dimensions": ["d_store", "d_product"],  # dropped d_customer
        })
        actual = golden.model_copy(update={"facts": [bad_fact]})
        diff = diff_catalogs(actual, golden)
        facts = _section(diff, "facts")
        assert not facts.ok
        change = facts.changed[0]
        assert change.id == "f_sales_line"
        assert "grain" in change.changes
        assert "conformed_dimensions" in change.changes

    def test_changed_dq_severity(self, golden):
        bad_dq = golden.data_quality_findings[0].model_copy(update={"severity": "low"})
        actual = golden.model_copy(
            update={"data_quality_findings": [bad_dq, golden.data_quality_findings[1]]}
        )
        diff = diff_catalogs(actual, golden)
        dq = _section(diff, "data_quality_findings")
        assert dq.changed[0].id == "DQ-001"
        assert dq.changed[0].changes["severity"] == ("high", "low")

    def test_changed_metric_name(self, golden):
        bad_metric = golden.facts[0].metrics[0].model_copy(update={"name": "Gross revenue"})
        bad_fact = golden.facts[0].model_copy(update={"metrics": [bad_metric]})
        actual = golden.model_copy(update={"facts": [bad_fact]})
        diff = diff_catalogs(actual, golden)
        metrics = _section(diff, "metrics")
        assert metrics.changed[0].changes["name"] == ("Net revenue", "Gross revenue")

    def test_prose_differences_are_ignored(self, golden):
        # Same structure, different wording on the DQ issue text → still passes.
        reworded = golden.data_quality_findings[0].model_copy(
            update={"issue": "customer identifier frequently absent"}
        )
        actual = golden.model_copy(
            update={"data_quality_findings": [reworded, golden.data_quality_findings[1]]}
        )
        diff = diff_catalogs(actual, golden)
        assert diff.ok  # issue text is prose — not compared


class TestRender:
    def test_report_lists_each_difference_kind(self, golden):
        actual = golden.model_copy(update={"sources": golden.sources[:2]})
        report = render_diff(diff_catalogs(actual, golden))
        assert "FAIL" in report
        assert "MISSING  S-003" in report
