"""Integration tests for :class:`EngagementRepo`.

Verifies that high-level writes route through the right serdes, land on the
right paths, and produce write-log entries with the right metadata.
"""

from __future__ import annotations

from datetime import date, datetime, timezone

import pytest

from data_platform_agents.discovery.repo import (
    EngagementRepo,
    EngagementRepoError,
    WriteLog,
)
from data_platform_agents.discovery.schemas import (
    CatalogFrontmatter,
    DecisionApprover,
    DecisionRecord,
    EmailEvidence,
    EngagementMeta,
    Owner,
    QuestionnaireResponse,
    RequirementsCatalog,
    SignOffCovers,
    SignOffPack,
    Signer,
)


# ---- fixtures ------------------------------------------------------------


@pytest.fixture
def repo(tmp_path) -> EngagementRepo:
    return EngagementRepo(tmp_path)


def _owner() -> Owner:
    return Owner(name="Maria B", role="Lead", email="maria@delivery-partner.com")


def _empty_catalog() -> RequirementsCatalog:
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


def _decision(id_: str = "D-0042", title: str = "Dedup to primary adviser") -> DecisionRecord:
    return DecisionRecord(
        id=id_,
        title=title,
        template_version="0.1",
        date_proposed=date(2026, 5, 14),
        proposer=_owner(),
        approver=DecisionApprover(name="Jane", role="business", email="jane@acme.com"),
    )


def _signoff(id_: str = "SO-use_case-01") -> SignOffPack:
    return SignOffPack(
        template_version="0.1",
        template_type="phase-signoff-pack",
        signoff_id=id_,
        phase="use_case",
        date_generated=date(2026, 5, 18),
        signers=[
            Signer(name="Jane", role="Business approver", email="jane@acme.com"),
            Signer(name="John", role="Technical approver", email="john@acme.com"),
        ],
        covers=SignOffCovers(use_cases=["UC-001"]),
    )


def _questionnaire() -> QuestionnaireResponse:
    return QuestionnaireResponse(
        template_version="0.1",
        template_type="client-intake-questionnaire",
        submitted_by="Jane Smith",
        submitted_on=date(2026, 5, 15),
        answers={"Q1.1": "Jane Smith, CEO"},
    )


# ---- construction --------------------------------------------------------


class TestConstruction:
    def test_nonexistent_root_raises(self, tmp_path):
        with pytest.raises(EngagementRepoError, match="does not exist"):
            EngagementRepo(tmp_path / "missing")

    def test_root_resolved_to_absolute(self, tmp_path):
        r = EngagementRepo(tmp_path)
        assert r.root.is_absolute()


# ---- catalog -------------------------------------------------------------


class TestCatalog:
    def test_read_before_write_raises(self, repo):
        with pytest.raises(EngagementRepoError, match="not found"):
            repo.read_catalog()

    def test_write_then_read_roundtrip(self, repo):
        c = _empty_catalog()
        path = repo.write_catalog(c, writer="catalog_maintainer", prompt_version="v1")
        assert path == repo.catalog_path()
        assert path.exists()
        c2 = repo.read_catalog()
        assert c2 == c

    def test_write_creates_directory(self, repo):
        # 02-requirements doesn't exist yet
        assert not (repo.root / "02-requirements").exists()
        repo.write_catalog(_empty_catalog(), writer="w")
        assert (repo.root / "02-requirements").exists()

    def test_write_logs_entry(self, repo):
        repo.write_catalog(
            _empty_catalog(),
            writer="catalog_maintainer",
            prompt_version="extract-v3",
            model="gpt-4o",
            input_hashes=["abc", "def"],
        )
        entries = repo.writelog.read()
        assert len(entries) == 1
        e = entries[0]
        assert e.artifact_type == "catalog"
        assert e.artifact_path == "02-requirements/requirements-catalog.yaml"
        assert e.writer == "catalog_maintainer"
        assert e.prompt_version == "extract-v3"
        assert e.model == "gpt-4o"
        assert e.input_hashes == ["abc", "def"]


# ---- decisions -----------------------------------------------------------


class TestDecisions:
    def test_write_uses_slug_filename(self, repo):
        d = _decision(id_="D-0042", title="Dedup clients to primary adviser")
        path = repo.write_decision(d, writer="decision_tracker")
        assert path.name == "D-0042-dedup-clients-to-primary-adviser.md"
        assert path.parent == repo.root / "03-decisions" / "records"

    def test_read_finds_existing_file_by_id(self, repo):
        d = _decision(id_="D-0042", title="Dedup")
        repo.write_decision(d, writer="w")
        # Read with just the ID — slug looked up from filesystem
        d2, body = repo.read_decision("D-0042")
        assert d2 == d

    def test_read_unknown_id_raises(self, repo):
        # Directory doesn't even exist
        with pytest.raises(EngagementRepoError, match="not found"):
            repo.read_decision("D-9999")

    def test_list_decisions_sorted_by_id(self, repo):
        repo.write_decision(_decision(id_="D-0042", title="x"), writer="w")
        repo.write_decision(_decision(id_="D-0001", title="y"), writer="w")
        repo.write_decision(_decision(id_="D-0017", title="z"), writer="w")
        ids = [d.id for d in repo.list_decisions()]
        assert ids == ["D-0001", "D-0017", "D-0042"]

    def test_list_decisions_empty(self, repo):
        assert repo.list_decisions() == []

    def test_body_preserved_through_write_read(self, repo):
        d = _decision()
        body = "## Context\n\nSome context.\n\n## Decision\n\nDo X.\n"
        repo.write_decision(d, body, writer="w")
        _, body2 = repo.read_decision(d.id)
        assert body2 == body

    def test_decision_path_without_title_for_new_raises(self, repo):
        # No existing file for D-9999 + no title to compute slug
        with pytest.raises(EngagementRepoError, match="no title"):
            repo.decision_path("D-9999")


# ---- sign-offs -----------------------------------------------------------


class TestSignOffs:
    def test_write_then_read(self, repo):
        p = _signoff()
        path = repo.write_signoff(p, writer="signoff_generator")
        assert path == repo.signoff_path(p.signoff_id)
        p2, _ = repo.read_signoff(p.signoff_id)
        assert p2 == p

    def test_list_signoffs(self, repo):
        repo.write_signoff(_signoff("SO-use_case-01"), writer="w")
        repo.write_signoff(_signoff("SO-data_custodians-01"), writer="w")
        ids = [p.signoff_id for p in repo.list_signoffs()]
        assert sorted(ids) == ["SO-data_custodians-01", "SO-use_case-01"]


# ---- questionnaire -------------------------------------------------------


class TestQuestionnaire:
    def test_write_then_read(self, repo):
        r = _questionnaire()
        repo.write_questionnaire(r, "2026-05-15-kickoff", writer="ingest")
        r2, _ = repo.read_questionnaire("2026-05-15-kickoff")
        assert r2 == r

    def test_extension_added_automatically(self, repo):
        r = _questionnaire()
        path = repo.write_questionnaire(r, "kickoff", writer="ingest")
        assert path.name == "kickoff.md"

    def test_lands_under_responses_dir(self, repo):
        r = _questionnaire()
        path = repo.write_questionnaire(r, "kickoff", writer="ingest")
        assert path.parent == repo.root / "00-intake" / "responses"


# ---- write-log integration ----------------------------------------------


class TestWriteLogIntegration:
    def test_writes_across_artifacts_all_logged(self, repo):
        repo.write_catalog(_empty_catalog(), writer="w1", prompt_version="p1")
        repo.write_decision(_decision(), writer="w2", prompt_version="p2")
        repo.write_signoff(_signoff(), writer="w3", prompt_version="p3")
        repo.write_questionnaire(_questionnaire(), "k", writer="w4")
        entries = repo.writelog.read()
        types = [e.artifact_type for e in entries]
        writers = [e.writer for e in entries]
        assert types == ["catalog", "decision", "signoff", "questionnaire"]
        assert writers == ["w1", "w2", "w3", "w4"]

    def test_log_path_relative_to_repo_root(self, repo):
        repo.write_catalog(_empty_catalog(), writer="w")
        e = repo.writelog.read()[0]
        # Path is relative; doesn't start with the temp dir prefix
        assert not e.artifact_path.startswith("/")
        assert e.artifact_path == "02-requirements/requirements-catalog.yaml"

    def test_writelog_lives_under_dot_engagement(self, repo):
        repo.write_catalog(_empty_catalog(), writer="w")
        assert repo.writelog.path == repo.root / ".engagement" / "writes.jsonl"
