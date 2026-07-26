"""Cross-artifact consolidation — one requirement, many citations (#58345).

Kingsway finding A2. Seven artifacts walked chronologically produced 31 use
cases and 78 user stories against a golden of 2 and 9 — and gpt-5.4 fragmented
*more* than gpt-4o, which is the signature of a structural problem rather than
a model-quality one. Every artifact is extracted in isolation, so the kickoff
mention, the deep-dive restatement and the sign-off confirmation of the same
requirement each arrived classified "new".

The behaviour these tests pin down: a repeat mention must make the existing
requirement **stronger** (another citation on the evidence trail), never mint a
second copy. Merging is deliberately exact-after-normalization here — the
deterministic floor. Semantic near-duplicates are the LLM's judgement and need
it to see the live catalogue, which is the other half of this ticket.
"""

from __future__ import annotations

from datetime import date

import pytest

from data_platform_agents.discovery.agents.catalog_merge import apply_proposals
from data_platform_agents.discovery.agents.catalog_models import (
    CatalogProposals,
    RequirementProposal,
)
from data_platform_agents.discovery.schemas.catalog import (
    CatalogFrontmatter,
    EngagementMeta,
    RequirementsCatalog,
)
from data_platform_agents.discovery.schemas.common import (
    EmailCitation,
    TranscriptCitation,
)

STORY = "As a supply chain director, I want a daily stock view so that I can spot stockouts"


def _catalog() -> RequirementsCatalog:
    return RequirementsCatalog(
        frontmatter=CatalogFrontmatter(
            template_version="0.2",
            template_type="requirements-catalog",
            engagement=EngagementMeta(client="Kingsway Retail", project="Trading Pack",
                                      start_date=date(2026, 6, 1)),
            phase="use_case",
        )
    )


def _citation(ref: str, kind: str = "transcript"):
    quote = "we need to see stock every morning"
    if kind == "email":
        return EmailCitation(message_id=f"<{ref}@kingswayretail.co.uk>",
                             sharepoint_url=f"https://example.invalid/{ref}", quote=quote)
    return TranscriptCitation(sharepoint_url=f"https://example.invalid/{ref}",
                              timestamp="00:04:11", quote=quote)


def _proposal(story: str = STORY, *, ref: str = "kickoff.vtt", kind: str = "transcript",
              classification: str = "new", target_id: str | None = None
              ) -> RequirementProposal:
    return RequirementProposal(
        story=story,
        classification=classification,
        target_id=target_id,
        use_case_title="Daily stock visibility",
        citation=_citation(ref, kind),
    )


def _ingest(cat, *proposals):
    return apply_proposals(cat, CatalogProposals(requirements=list(proposals)))


class TestRepeatMentionsConsolidate:
    def test_same_requirement_from_a_second_artifact_does_not_create_a_second_story(self):
        cat, _ = _ingest(_catalog(), _proposal(ref="kickoff.vtt"))
        cat, report = _ingest(cat, _proposal(ref="deepdive.vtt"))

        assert len(cat.user_stories) == 1
        assert report.added == []
        assert report.merged and report.merged[0][0] == cat.user_stories[0].id

    def test_the_second_mention_accumulates_its_citation(self):
        """The acceptance criterion: evidence accumulates onto one item."""
        cat, _ = _ingest(_catalog(), _proposal(ref="kickoff.vtt"))
        cat, _ = _ingest(cat, _proposal(ref="deepdive.vtt", kind="transcript"))
        cat, _ = _ingest(cat, _proposal(ref="signoff.eml", kind="email"))

        story = cat.user_stories[0]
        assert len(story.source) == 3
        assert {c.type for c in story.source} == {"transcript", "email"}

    def test_re_ingesting_the_same_artifact_adds_no_citation(self):
        """Idempotency: same citation, nothing new to record."""
        cat, _ = _ingest(_catalog(), _proposal(ref="kickoff.vtt"))
        cat, report = _ingest(cat, _proposal(ref="kickoff.vtt"))

        assert len(cat.user_stories) == 1
        assert len(cat.user_stories[0].source) == 1
        assert report.skipped_duplicates == [cat.user_stories[0].id]
        assert report.merged == []

    def test_a_genuinely_different_requirement_is_still_added(self):
        """Consolidation must not swallow distinct requirements."""
        cat, _ = _ingest(_catalog(), _proposal(ref="kickoff.vtt"))
        cat, report = _ingest(cat, _proposal(
            story="As a finance lead, I want net revenue defined so that the pack ties out",
            ref="definitions.eml", kind="email"))

        assert len(cat.user_stories) == 2
        assert len(report.added) == 1


class TestLLMDuplicateClassification:
    def test_confirmed_duplicate_merges_rather_than_dropping_the_citation(self):
        """Was the core bug: a confirmed duplicate was skipped, and the second
        mention's citation was silently lost."""
        cat, _ = _ingest(_catalog(), _proposal(ref="kickoff.vtt"))
        existing_id = cat.user_stories[0].id

        cat, report = _ingest(cat, _proposal(
            story="Daily stock visibility for the supply chain director",
            ref="deepdive.vtt", classification="duplicate", target_id=existing_id))

        assert len(cat.user_stories) == 1
        assert len(cat.user_stories[0].source) == 2
        assert report.merged == [(existing_id, "transcript")]

    def test_unresolvable_duplicate_attaches_to_a_text_match_instead_of_fragmenting(self):
        """The LLM says duplicate but names no target. Adding it as new is what
        fragments the catalogue, so fall back to the deterministic match."""
        cat, _ = _ingest(_catalog(), _proposal(ref="kickoff.vtt"))
        cat, report = _ingest(cat, _proposal(
            ref="deepdive.vtt", classification="duplicate", target_id=None))

        assert len(cat.user_stories) == 1
        assert report.added == []
        assert report.merged

    def test_unresolvable_duplicate_with_no_match_is_still_added(self):
        """Not a licence to drop requirements: with nothing to merge onto, the
        proposal is written rather than lost."""
        cat, _ = _ingest(_catalog(), _proposal(ref="kickoff.vtt"))
        cat, report = _ingest(cat, _proposal(
            story="As an ops lead, I want supplier lead times so that I can plan reorders",
            ref="deepdive.vtt", classification="duplicate", target_id=None))

        assert len(cat.user_stories) == 2
        assert len(report.added) == 1

    def test_duplicate_of_a_superseded_story_follows_the_chain_to_the_live_tip(self):
        cat, _ = _ingest(_catalog(), _proposal(ref="kickoff.vtt"))
        old_id = cat.user_stories[0].id

        refined = "As a supply chain director, I want a daily stock view by store and SKU"
        cat, _ = _ingest(cat, _proposal(story=refined, ref="deepdive.vtt",
                                        classification="refines", target_id=old_id))
        tip_id = next(s.id for s in cat.user_stories if s.superseded_by is None)

        cat, report = _ingest(cat, _proposal(story="restated", ref="signoff.eml",
                                             kind="email", classification="duplicate",
                                             target_id=old_id))

        # apply_proposals is pure — re-read from the returned catalog rather
        # than holding a reference across the deep copy.
        tip = next(s for s in cat.user_stories if s.id == tip_id)
        assert report.merged == [(tip_id, "email")]
        assert len(cat.user_stories) == 2          # old + tip, no third copy
        assert any(c.type == "email" for c in tip.source)


class TestConvergence:
    def test_seven_mentions_of_one_requirement_converge_to_one_story(self):
        """The shape of the Kingsway run, in miniature: one requirement raised
        across every artifact must not become seven."""
        cat = _catalog()
        refs = ["intake.md", "kickoff.vtt", "definitions.eml", "deepdive.vtt",
                "snapshot.eml", "review.vtt", "signoff.eml"]
        for ref in refs:
            kind = "email" if ref.endswith(".eml") else "transcript"
            cat, _ = _ingest(cat, _proposal(ref=ref, kind=kind))

        assert len(cat.user_stories) == 1
        assert len(cat.user_stories[0].source) == len(refs)

    def test_use_cases_do_not_multiply_with_repeat_mentions(self):
        cat = _catalog()
        for ref in ("kickoff.vtt", "deepdive.vtt", "review.vtt"):
            cat, _ = _ingest(cat, _proposal(ref=ref))

        assert len(cat.use_cases) == 1
