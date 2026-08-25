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
        assert not diff.ok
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
        assert metrics.missing == ["M-001"]
        assert metrics.extra == ["M-001"]

    def test_metric_technical_qualifiers_preserve_business_identity(self, golden):
        alias = golden.facts[0].metrics[0].model_copy(
            update={"name": "net_revenue_ex_vat"})
        actual = golden.model_copy(update={
            "facts": [golden.facts[0].model_copy(update={"metrics": [alias]})],
        })
        metrics = _section(diff_catalogs(actual, golden), "metrics")
        assert metrics.missing == []
        assert metrics.extra == []

    def test_arbitrary_ids_do_not_change_semantic_matching(self, golden):
        actual = golden.model_copy(deep=True)
        source_map = {}
        for index, source in enumerate(actual.sources, 901):
            old = source.id
            source.id = f"S-{index}"
            source_map[old] = source.id
        silver_map = {}
        for index, entity in enumerate(actual.silver_entities, 901):
            old = entity.id
            entity.id = f"SE-{index}"
            entity.sources = [source_map.get(x, x) for x in entity.sources]
            silver_map[old] = entity.id
        for index, dimension in enumerate(actual.dimensions, 901):
            dimension.id = f"D-{index}"
            if dimension.source_silver_entity:
                dimension.source_silver_entity = silver_map[dimension.source_silver_entity]
        for fact in actual.facts:
            fact.source_silver_entities = [silver_map.get(x, x)
                                            for x in fact.source_silver_entities]
        for index, finding in enumerate(actual.data_quality_findings, 901):
            finding.id = f"DQ-{index}"
            finding.source_id = source_map[finding.source_id]
        actual = type(golden).model_validate(actual.model_dump(mode="json"))

        diff = diff_catalogs(actual, golden)
        assert diff.ok
        assert diff.counts()["missing"] == 0
        assert diff.counts()["extra"] == 0

    def test_combined_golden_source_matches_specific_physical_source(self, golden):
        combined = golden.sources[0].model_copy(
            update={"name": "Vista POS + web checkout order store"})
        expected = golden.model_copy(update={
            "sources": [combined, *golden.sources[1:]],
        })
        specific = golden.sources[0].model_copy(update={"name": "Vista POS"})
        actual = golden.model_copy(update={"sources": [specific, *golden.sources[1:]]})
        diff = diff_catalogs(actual, expected)
        assert _section(diff, "sources").missing == []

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
