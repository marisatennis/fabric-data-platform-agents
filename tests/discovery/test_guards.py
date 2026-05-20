"""Tests for the discovery-agent guards.

Each policy gets direct unit tests; the WriteMetadataPolicy also has
integration tests through :class:`EngagementRepo` to confirm bad writes are
rejected *before* the file is touched.
"""

from __future__ import annotations

from datetime import date

import pytest

from data_platform_agents.discovery.guards import (
    ContradictionResolutionPolicy,
    DraftsOnlyEmailPolicy,
    GuardViolation,
    PhaseTransitionPolicy,
    WriteMetadataPolicy,
)
from data_platform_agents.discovery.repo import EngagementRepo
from data_platform_agents.discovery.schemas import (
    CatalogFrontmatter,
    EngagementMeta,
    RequirementsCatalog,
)


# ----- WriteMetadataPolicy -----------------------------------------------


class TestWriteMetadataPolicy:
    def _ok(self):
        return dict(
            writer="catalog_maintainer",
            prompt_version="extract-v3",
            model="gpt-4o",
            input_hashes=["abc123"],
        )

    def test_valid_passes(self):
        WriteMetadataPolicy().check(**self._ok())

    def test_empty_writer_rejected(self):
        with pytest.raises(GuardViolation, match="writer"):
            WriteMetadataPolicy().check(**{**self._ok(), "writer": ""})

    def test_whitespace_writer_rejected(self):
        with pytest.raises(GuardViolation, match="writer"):
            WriteMetadataPolicy().check(**{**self._ok(), "writer": "   "})

    def test_missing_prompt_version_rejected(self):
        with pytest.raises(GuardViolation, match="prompt_version"):
            WriteMetadataPolicy().check(**{**self._ok(), "prompt_version": None})

    def test_empty_prompt_version_rejected(self):
        with pytest.raises(GuardViolation, match="prompt_version"):
            WriteMetadataPolicy().check(**{**self._ok(), "prompt_version": ""})

    def test_missing_model_rejected_by_default(self):
        with pytest.raises(GuardViolation, match="model"):
            WriteMetadataPolicy().check(**{**self._ok(), "model": None})

    def test_model_optional_when_disabled(self):
        WriteMetadataPolicy(require_model=False).check(
            **{**self._ok(), "model": None}
        )

    def test_empty_input_hashes_rejected(self):
        with pytest.raises(GuardViolation, match="input_hashes"):
            WriteMetadataPolicy().check(**{**self._ok(), "input_hashes": []})

    def test_none_input_hashes_rejected(self):
        with pytest.raises(GuardViolation, match="input_hashes"):
            WriteMetadataPolicy().check(**{**self._ok(), "input_hashes": None})


class TestWriteMetadataPolicyViaRepo:
    """Confirm the policy fires *before* anything touches disk."""

    def _catalog(self) -> RequirementsCatalog:
        return RequirementsCatalog(
            frontmatter=CatalogFrontmatter(
                template_version="0.2",
                template_type="requirements-catalog",
                engagement=EngagementMeta(
                    client="Acme", project="dp", start_date=date(2026, 5, 15)
                ),
                phase="use_case",
            )
        )

    def test_repo_without_policy_allows_lax_writes(self, tmp_path):
        repo = EngagementRepo(tmp_path)
        repo.write_catalog(self._catalog(), writer="lax")
        assert repo.catalog_path().exists()

    def test_repo_with_policy_rejects_missing_metadata(self, tmp_path):
        repo = EngagementRepo(tmp_path, write_policy=WriteMetadataPolicy())
        with pytest.raises(GuardViolation):
            repo.write_catalog(self._catalog(), writer="strict")
        # File MUST NOT exist — guard fires before disk touch
        assert not repo.catalog_path().exists()
        # Log MUST NOT have an entry for the failed write
        assert repo.writelog.read() == []

    def test_repo_with_policy_allows_full_metadata(self, tmp_path):
        repo = EngagementRepo(tmp_path, write_policy=WriteMetadataPolicy())
        repo.write_catalog(
            self._catalog(),
            writer="catalog_maintainer",
            prompt_version="v1",
            model="gpt-4o",
            input_hashes=["sha:abc"],
        )
        assert repo.catalog_path().exists()
        assert len(repo.writelog.read()) == 1

    def test_repo_with_policy_rejects_questionnaire_write(self, tmp_path):
        # Make sure the policy applies to *all four* artifact types, not just catalog.
        from data_platform_agents.discovery.schemas import QuestionnaireResponse

        repo = EngagementRepo(tmp_path, write_policy=WriteMetadataPolicy())
        r = QuestionnaireResponse(
            template_version="0.1",
            template_type="client-intake-questionnaire",
            submitted_by="J",
            submitted_on=date(2026, 5, 15),
            answers={"Q1.1": "x"},
        )
        with pytest.raises(GuardViolation):
            repo.write_questionnaire(r, "k", writer="ingest")
        assert not repo.questionnaire_path("k").exists()


# ----- DraftsOnlyEmailPolicy ---------------------------------------------


class TestDraftsOnlyEmailPolicy:
    def test_draft_allowed(self):
        DraftsOnlyEmailPolicy().check(
            kind="draft", recipient="jane@acme.com", subject="Follow-up"
        )

    def test_send_rejected(self):
        with pytest.raises(GuardViolation, match="drafts-only"):
            DraftsOnlyEmailPolicy().check(
                kind="send", recipient="jane@acme.com", subject="Follow-up"
            )

    def test_unknown_kind_rejected(self):
        with pytest.raises(GuardViolation, match="Unknown email kind"):
            DraftsOnlyEmailPolicy().check(
                kind="schedule",  # type: ignore[arg-type]
                recipient="x@y.com",
                subject="X",
            )


# ----- ContradictionResolutionPolicy --------------------------------------


class TestContradictionResolutionPolicy:
    def test_no_change_passes(self):
        ContradictionResolutionPolicy().check_transition(
            oq_id="OQ-001",
            from_status="open",
            to_status="open",
            by_human=False,
        )

    def test_reopen_allowed_without_human(self):
        # Going *back* to open is fine — the agent can re-open if new evidence appears
        ContradictionResolutionPolicy().check_transition(
            oq_id="OQ-001",
            from_status="resolved",
            to_status="open",
            by_human=False,
        )

    def test_resolve_without_human_rejected(self):
        with pytest.raises(GuardViolation, match="by_human=True"):
            ContradictionResolutionPolicy().check_transition(
                oq_id="OQ-001",
                from_status="open",
                to_status="resolved",
                by_human=False,
            )

    def test_defer_without_human_rejected(self):
        with pytest.raises(GuardViolation, match="by_human=True"):
            ContradictionResolutionPolicy().check_transition(
                oq_id="OQ-001",
                from_status="open",
                to_status="deferred",
                by_human=False,
            )

    def test_resolve_with_human_passes(self):
        ContradictionResolutionPolicy().check_transition(
            oq_id="OQ-001",
            from_status="open",
            to_status="resolved",
            by_human=True,
        )


# ----- PhaseTransitionPolicy ----------------------------------------------


class TestPhaseTransitionPolicy:
    def test_forward_one_step_passes(self):
        PhaseTransitionPolicy().check(
            from_phase="use_case", to_phase="data_custodians"
        )
        PhaseTransitionPolicy().check(
            from_phase="data_custodians", to_phase="sources_quality"
        )
        PhaseTransitionPolicy().check(
            from_phase="sources_quality", to_phase="design_refinement"
        )
        PhaseTransitionPolicy().check(
            from_phase="design_refinement", to_phase="locked"
        )

    def test_same_phase_passes(self):
        # Re-saving the catalog without a phase change is fine
        PhaseTransitionPolicy().check(
            from_phase="use_case", to_phase="use_case"
        )

    def test_skipping_a_phase_rejected(self):
        with pytest.raises(GuardViolation, match="skips"):
            PhaseTransitionPolicy().check(
                from_phase="use_case", to_phase="sources_quality"
            )

    def test_skipping_multiple_phases_rejected(self):
        with pytest.raises(GuardViolation, match="skips"):
            PhaseTransitionPolicy().check(
                from_phase="use_case", to_phase="locked"
            )

    def test_rollback_without_flag_rejected(self):
        with pytest.raises(GuardViolation, match="rollback"):
            PhaseTransitionPolicy().check(
                from_phase="sources_quality", to_phase="use_case"
            )

    def test_rollback_with_flag_passes(self):
        PhaseTransitionPolicy().check(
            from_phase="sources_quality",
            to_phase="use_case",
            allow_back=True,
        )

    def test_unknown_phase_rejected(self):
        with pytest.raises(GuardViolation, match="Unknown phase"):
            PhaseTransitionPolicy().check(
                from_phase="bogus",  # type: ignore[arg-type]
                to_phase="use_case",
            )
