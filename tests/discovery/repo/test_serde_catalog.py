"""Tests for the requirements-catalog YAML serde."""

from __future__ import annotations

from datetime import date

import pytest

from data_platform_agents.discovery.repo import _serde_catalog as serde
from data_platform_agents.discovery.schemas import (
    CatalogFrontmatter,
    EngagementMeta,
    Fact,
    Metric,
    Owner,
    QuestionnaireCitation,
    RequirementsCatalog,
    Source,
    UseCase,
    UserStory,
)


def _owner() -> Owner:
    return Owner(name="Jane Smith", role="Head of Sales", email="jane@acme.com")


def _frontmatter() -> CatalogFrontmatter:
    return CatalogFrontmatter(
        template_version="0.2",
        template_type="requirements-catalog",
        engagement=EngagementMeta(
            client="Acme", project="data-platform", start_date=date(2026, 5, 15)
        ),
        phase="use_case",
    )


def _populated_catalog() -> RequirementsCatalog:
    return RequirementsCatalog(
        frontmatter=_frontmatter(),
        use_cases=[
            UseCase(
                id="UC-001",
                title="Adviser performance vs target",
                audience="Sales leadership",
                sponsor=_owner(),
                success_criteria="Identify underperformers in monthly review",
                status="draft",
                source=[QuestionnaireCitation(ref="Q2.3a")],
            )
        ],
        user_stories=[
            UserStory(
                id="US-014",
                story="As a sales director I want AUM by adviser by month",
                use_case="UC-001",
                owner=_owner(),
                linked_metrics=["M-007"],
            )
        ],
        sources=[
            Source(
                id="S-001",
                name="Salesforce CRM",
                business_owner=_owner(),
                technical_owner=_owner(),
                data_owner=_owner(),
                refresh_cadence="nightly",
            )
        ],
        facts=[
            Fact(
                name="f_monthly_adviser_aum",
                grain="one row per (adviser, product, month)",
                source_silver_entities=["SE-001"],
                conformed_dimensions=["d_date", "d_adviser"],
                owner=_owner(),
                metrics=[
                    Metric(
                        id="M-007",
                        name="AUM",
                        variations=["spot", "MoM", "YTD"],
                        definition="sum(position.market_value) at month-end",
                        used_by_stories=["US-014"],
                        placement="Page 1 — Adviser Scorecard",
                        metric_owner=_owner(),
                    )
                ],
            )
        ],
    )


class TestRoundTrip:
    def test_empty_catalog(self):
        c = RequirementsCatalog(frontmatter=_frontmatter())
        text = serde.dumps(c)
        c2 = serde.loads(text)
        assert c2 == c

    def test_catalog_without_top_level_metrics_remains_backward_compatible(self):
        """Existing YAML fixtures must load without requiring the additive field."""
        text = serde.dumps(_populated_catalog())
        data_without_metrics = "\n".join(
            line for line in text.splitlines() if line != "metrics: []"
        )

        catalog = serde.loads(data_without_metrics)

        assert catalog.metrics == []
        assert catalog.facts[0].metrics[0].id == "M-007"

    def test_top_level_metrics_round_trip_exactly(self):
        """Requirement-level metrics must survive persistence before facts exist."""
        metric = Metric(
            id="M-008",
            name="Customer lifetime value",
            definition="Discounted net margin across the customer relationship",
            used_by_stories=["US-014"],
            placement="Page 2 — Customer Value",
            metric_owner=_owner(),
        )
        catalog = RequirementsCatalog(
            frontmatter=_frontmatter(),
            metrics=[metric],
        )

        text = serde.dumps(catalog)
        reloaded = serde.loads(text)

        assert "metrics:" in text
        assert reloaded == catalog
        assert reloaded.metrics == [metric]

    def test_populated_catalog(self):
        c = _populated_catalog()
        text = serde.dumps(c)
        c2 = serde.loads(text)
        assert c2 == c

    def test_yaml_is_block_style(self):
        c = _populated_catalog()
        text = serde.dumps(c)
        # Block style means no flow-style braces/brackets in the top-level structure
        assert "{" not in text.split("\n")[0]
        # Frontmatter section is first (model field order preserved)
        assert text.index("frontmatter:") < text.index("use_cases:")


class TestValidation:
    def test_non_mapping_top_level_raises(self):
        with pytest.raises(serde.CatalogSerdeError, match="must be a mapping"):
            serde.loads("- a\n- b\n")

    def test_invalid_yaml_raises(self):
        with pytest.raises(serde.CatalogSerdeError, match="YAML parse error"):
            serde.loads("frontmatter: [unclosed\n")

    def test_schema_violation_surfaces(self):
        # Missing required 'frontmatter' key — pydantic validation will fire
        from pydantic import ValidationError

        with pytest.raises(ValidationError):
            serde.loads("use_cases: []\n")


class TestFileIO:
    def test_dump_load_file(self, tmp_path):
        c = _populated_catalog()
        path = tmp_path / "requirements-catalog.yaml"
        serde.dump_file(path, c)
        c2 = serde.load_file(path)
        assert c2 == c

    def test_file_load_error_includes_path(self, tmp_path):
        path = tmp_path / "broken.yaml"
        path.write_text("frontmatter: [unclosed")
        with pytest.raises(serde.CatalogSerdeError, match=str(path)):
            serde.load_file(path)
