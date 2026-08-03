"""Tests for deterministic source profiling (#56411).

Exercises the profiler against the synthetic CRM source (see conftest) with its
planted nulls and one orphaned foreign key.
"""

from __future__ import annotations

import pytest

from data_platform_agents.modelling.profiling import profile_source


@pytest.fixture
def report(crm_source, crm_fk_hints):
    return profile_source(crm_source, foreign_key_hints=crm_fk_hints)


class TestSchemaEnumeration:
    def test_lists_both_tables(self, crm_source):
        assert sorted(crm_source.list_tables()) == ["adviser", "contact"]

    def test_schema_reports_columns_and_nullability(self, crm_source):
        schema = crm_source.get_schema("contact")
        by_name = {c.name: c for c in schema.columns}
        assert by_name["contact_id"].nullable is False
        assert by_name["email"].nullable is True
        assert "TEXT" in by_name["email"].data_type

    def test_unknown_table_rejected(self, crm_source):
        with pytest.raises(ValueError):
            crm_source.get_schema("does_not_exist")


class TestColumnProfiling:
    def test_row_counts(self, report):
        assert report.table("contact").row_count == 5
        assert report.table("adviser").row_count == 3
        assert report.total_rows == 8

    def test_null_rate(self, report):
        email = report.table("contact").column("email")
        assert email.null_count == 1
        assert email.null_rate == pytest.approx(0.2)

    def test_candidate_key_detection(self, report):
        contact = report.table("contact")
        # contact_id is unique + non-null; adviser_ref has a null and dupes.
        assert contact.candidate_keys() == ["contact_id"]
        assert contact.column("adviser_ref").is_candidate_key is False

    def test_cardinality(self, report):
        # status has 2 distinct values over 5 non-null rows.
        status = report.table("contact").column("status")
        assert status.distinct_count == 2
        assert status.cardinality == pytest.approx(2 / 5)


class TestPiiDetection:
    def test_email_and_phone_and_name(self, report):
        contact = report.table("contact")
        assert "email" in contact.column("email").pii_categories
        assert "phone" in contact.column("phone").pii_categories
        assert "name" in contact.column("first_name").pii_categories

    def test_non_pii_column_is_clean(self, report):
        assert report.table("contact").column("status").pii_categories == []

    def test_report_pii_summary(self, report):
        assert report.contains_pii is True
        assert {"email", "phone", "name"} <= set(report.pii_categories)


class TestReferentialGaps:
    def test_orphan_detected(self, report):
        gap = report.referential_gaps[0]
        assert (gap.from_table, gap.from_column) == ("contact", "adviser_ref")
        # 4 non-null adviser_refs checked; ADV-999 is the one orphan.
        assert gap.checked == 4
        assert gap.orphan_count == 1
        assert gap.orphan_rate == pytest.approx(0.25)

    def test_no_hints_means_no_gaps(self, crm_source):
        assert profile_source(crm_source).referential_gaps == []


class TestSampling:
    def test_sample_limit_flags_truncation(self, crm_source):
        # Limit below the 5-row contact table → flagged as sampled.
        report = profile_source(crm_source, sample_limit=2)
        assert report.table("contact").sampled is True
        assert report.table("contact").row_count == 2

    def test_full_scan_not_flagged(self, report):
        assert report.table("contact").sampled is False
