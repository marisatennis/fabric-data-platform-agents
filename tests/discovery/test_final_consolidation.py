from datetime import date

from data_platform_agents.discovery.agents.consolidation import (
    ConsolidationGroup, ConsolidationPlan, apply_consolidation,
)
from data_platform_agents.discovery.schemas import (
    CatalogFrontmatter, EngagementMeta, Owner, QuestionnaireCitation,
    RequirementsCatalog, UseCase, UserStory,
)


def _catalog() -> RequirementsCatalog:
    owner = Owner(name="TBD", role="stakeholder")
    citation = QuestionnaireCitation(ref="Q2.2")
    return RequirementsCatalog(
        frontmatter=CatalogFrontmatter(
            template_version="0.2", template_type="requirements-catalog",
            engagement=EngagementMeta(client="Kingsway", project="Retail",
                                      start_date=date(2026, 6, 1)), phase="use_case"),
        use_cases=[
            UseCase(id="UC-001", title="Trading pack", audience="Exec", sponsor=owner,
                    success_criteria="Monday pack", source=[citation]),
            UseCase(id="UC-002", title="Daily channel reporting", audience="Exec",
                    sponsor=owner, success_criteria="Daily split"),
        ],
        user_stories=[
            UserStory(id="US-001", story="Automate the trading pack", use_case="UC-001",
                      owner=owner, source=[citation], linked_metrics=["M-001"]),
            UserStory(id="US-002", story="Show online and store daily", use_case="UC-002",
                      owner=owner, source=[QuestionnaireCitation(ref="Q2.3")],
                      linked_metrics=["M-002"]),
        ],
    )


def test_consolidation_preserves_evidence_links_and_history():
    plan = ConsolidationPlan(
        story_groups=[ConsolidationGroup(canonical_id="US-001", member_ids=["US-002"],
                                         rationale="same trading outcome")],
        use_case_groups=[ConsolidationGroup(canonical_id="UC-001", member_ids=["UC-002"],
                                            rationale="same trading capability")],
    )
    cat, report = apply_consolidation(_catalog(), plan)
    assert cat.user_stories[1].superseded_by == "US-001"
    assert cat.use_cases[1].superseded_by == "UC-001"
    assert {c.ref for c in cat.user_stories[0].source} == {"Q2.2", "Q2.3"}
    assert cat.user_stories[0].linked_metrics == ["M-001", "M-002"]
    assert report.wrote_anything


def test_confirmed_or_approved_members_are_never_auto_retired():
    cat = _catalog()
    cat.user_stories[1].status = "approved"
    cat.use_cases[1].status = "confirmed"
    plan = ConsolidationPlan(
        story_groups=[ConsolidationGroup(canonical_id="US-001", member_ids=["US-002"],
                                         rationale="similar")],
        use_case_groups=[ConsolidationGroup(canonical_id="UC-001", member_ids=["UC-002"],
                                            rationale="similar")],
    )
    out, report = apply_consolidation(cat, plan)
    assert out.user_stories[1].superseded_by is None
    assert out.use_cases[1].superseded_by is None
    assert len(report.rejected) == 2


def test_reapplying_plan_is_idempotent():
    plan = ConsolidationPlan(story_groups=[ConsolidationGroup(
        canonical_id="US-001", member_ids=["US-002"], rationale="same")])
    once, _ = apply_consolidation(_catalog(), plan)
    twice, report = apply_consolidation(once, plan)
    assert twice == once
    assert report.superseded_stories == []
