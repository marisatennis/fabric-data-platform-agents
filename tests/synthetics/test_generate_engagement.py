"""End-to-end: a non-retail brief generates a complete, self-consistent
fixture — proving the suite isn't a Kingsway re-skin.

The scenario is a general insurer: claims (event stream) + open-reserve
levels (periodic snapshot), planted issues across three systems.
"""

from __future__ import annotations

from datetime import date
from pathlib import Path

import pytest
import yaml

from data_platform_agents.synthetics.designer import design
from data_platform_agents.synthetics.schemas import ScenarioBrief
from data_platform_agents.synthetics.workflow import generate_engagement

BRIEF = ScenarioBrief(
    engagement_key="harborview",
    client_name="Harborview Mutual",
    sector="insurance",
    project_name="Fabric Data Platform — Claims & Reserves",
    start_date=date(2026, 9, 14),
    people=[
        {"name": "Claire Bennett", "role": "Claims Director"},
        {"name": "Rob Ellis", "role": "Finance Controller"},
        {"name": "Sunita Rao", "role": "Head of Reserving"},
        {"name": "Gareth Lloyd", "role": "IT Platform Lead"},
    ],
    products=[
        {"key": "claims", "title": "Claims analytics", "shape": "event_stream",
         "sponsor": "Claire Bennett",
         "metrics": ["claims incurred", "claims frequency", "average cost per claim"],
         "success_criterion": "claims pack ready before the Monday exec call"},
        {"key": "reserves", "title": "Reserve monitoring", "shape": "periodic_snapshot",
         "sponsor": "Sunita Rao",
         "metrics": ["open reserve", "reserve movement"],
         "success_criterion": "previous day's reserve position by 08:00 daily"},
    ],
    systems=[
        {"key": "claims_core", "name": "ClaimCenter (claims core)",
         "vendor": "Guidewire", "business_owner": "Claire Bennett",
         "technical_owner": "Gareth Lloyd", "refresh_cadence": "nightly",
         "contains_pii": True},
        {"key": "policy_master", "name": "Policy product master",
         "business_owner": "Rob Ellis", "technical_owner": "Gareth Lloyd",
         "refresh_cadence": "weekly full reload"},
        {"key": "reserving_system", "name": "Reserving engine",
         "business_owner": "Sunita Rao", "technical_owner": "Gareth Lloyd",
         "refresh_cadence": "nightly"},
    ],
    dq_picks=[
        {"kind": "orphan_child_fk", "system": "policy_master",
         "story": "claim lines reference products purged from the policy master",
         "severity": "high"},
        {"kind": "duplicate_natural_key", "system": "policy_master",
         "story": "the January re-import left duplicate product rows",
         "severity": "high"},
        {"kind": "stale_reference", "system": "claims_core",
         "story": "the newest branch handles claims but is missing from the branch list",
         "severity": "high"},
        {"kind": "null_rate", "system": "claims_core",
         "story": "phone-reported claims often have no policyholder attached",
         "severity": "medium"},
        {"kind": "negative_values", "system": "reserving_system",
         "story": "one branch posts uncorrected negative reserve adjustments",
         "severity": "medium"},
        {"kind": "missing_partition", "system": "reserving_system",
         "story": "the reserve snapshot occasionally skips a branch-night",
         "severity": "medium"},
    ],
    contradictions=2,
    scale_rows=400,
    seed=20260914,
    vocab={"site": "branch", "item": "policy product", "actor": "policyholder",
           "event": "claim", "event_line": "claim line", "level": "open reserve"},
)


@pytest.fixture(scope="module")
def fixture_dir(tmp_path_factory) -> Path:
    out = tmp_path_factory.mktemp("harborview")
    result = generate_engagement(BRIEF, out)
    assert result.ok, f"generation problems: {result.problems}"
    return out


def test_generation_passes_the_gate(fixture_dir: Path):
    # the fixture asserted result.ok — this test exists to name the guarantee
    assert (fixture_dir / "README.md").exists()


def test_layout_complete(fixture_dir: Path):
    assert (fixture_dir / "expected" / "requirements-catalog.yaml").exists()
    assert list((fixture_dir / "expected" / "decisions").glob("D-*.md"))
    assert list((fixture_dir / "discovery-inputs" / "transcripts").glob("*.vtt"))
    assert list((fixture_dir / "discovery-inputs" / "emails").glob("*.eml"))
    assert list((fixture_dir / "discovery-inputs" / "intake").glob("*.md"))
    assert (fixture_dir / "source-data" / "claims_core" / "claims.csv").exists()
    assert (fixture_dir / "scenario-spec.yaml").exists()


def test_golden_catalogue_validates_and_is_domain_worded(fixture_dir: Path):
    from data_platform_agents.discovery.schemas.catalog import RequirementsCatalog

    raw = (fixture_dir / "expected" / "requirements-catalog.yaml").read_text()
    cat = RequirementsCatalog.model_validate(yaml.safe_load(raw))
    assert cat.frontmatter.engagement.client == "Harborview Mutual"
    fact_names = {f.name for f in cat.facts}
    assert "f_claim_line" in fact_names            # vocab drove the naming
    assert any("snapshot" in n for n in fact_names)
    shared = set.intersection(*(set(f.conformed_dimensions) for f in cat.facts))
    assert {"d_branch", "d_policy_product", "d_date"} <= shared
    assert len(cat.data_quality_findings) == len(BRIEF.dq_picks)


def test_planted_issues_signed_and_present(fixture_dir: Path):
    spec = yaml.safe_load((fixture_dir / "scenario-spec.yaml").read_text())
    planted = spec["planted"]
    assert len(planted) == len(BRIEF.dq_picks)
    dup = next(p for p in planted if p["kind"] == "duplicate_natural_key")
    assert len(dup["signature"]["dup_keys"]) == 3
    stale = next(p for p in planted if p["kind"] == "stale_reference")
    assert stale["signature"]["entity_key"].startswith("ST-")


def test_transcripts_parse_with_discovery_normalizer(fixture_dir: Path):
    from data_platform_agents.discovery.normalizers import transcript as vtt

    for f in (fixture_dir / "discovery-inputs" / "transcripts").glob("*.vtt"):
        t = vtt.parse_file(f)
        assert len(t.turns) > 5
        assert "Rachel Adams" in t.speakers  # facilitator present


def test_determinism_same_brief_same_bytes(tmp_path):
    a = tmp_path / "a"
    b = tmp_path / "b"
    ra = generate_engagement(BRIEF, a)
    rb = generate_engagement(BRIEF, b)
    assert ra.ok and rb.ok
    for fa in sorted(a.rglob("*.csv")):
        fb = b / fa.relative_to(a)
        assert fa.read_bytes() == fb.read_bytes(), f"nondeterministic: {fa.name}"
    ca = (a / "expected" / "requirements-catalog.yaml").read_bytes()
    cb = (b / "expected" / "requirements-catalog.yaml").read_bytes()
    assert ca == cb


def test_designer_rejects_impossible_pick():
    """A snapshot-only DQ pick without a snapshot product must fail loudly."""
    bad = BRIEF.model_copy(deep=True)
    bad.products = [p for p in bad.products if p.shape == "event_stream"]
    with pytest.raises(ValueError, match="does not generate"):
        design(bad)
