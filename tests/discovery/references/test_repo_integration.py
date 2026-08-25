"""Integration tests: EngagementRepo references API end-to-end."""

from __future__ import annotations

from pathlib import Path

import pytest

from data_platform_agents.discovery.repo import (
    EngagementRepo,
    EngagementRepoError,
)


@pytest.fixture
def repo(tmp_path) -> EngagementRepo:
    return EngagementRepo(tmp_path)


def _drop_text_file(p: Path, content: str = "hello\n") -> Path:
    p.write_text(content, encoding="utf-8")
    return p


class TestAddReference:
    def test_basic_add(self, repo, tmp_path):
        src = _drop_text_file(tmp_path / "src.txt", "AUM = Assets Under Management.\n")
        entry = repo.add_reference(
            src,
            title="Glossary",
            description="One term.",
            added_by="Maria (Delivery Partner)",
            source="Synthetic test",
            classification="internal",
        )
        assert entry.id == "src"
        assert entry.content_type == "txt"
        assert entry.classification == "internal"
        # File copied to 06-references/
        assert (repo.root / "06-references" / "src.txt").exists()
        # Sidecar written
        assert (repo.root / "06-references" / "src.txt.meta.yaml").exists()

    def test_hash_matches_file_content(self, repo, tmp_path):
        src = _drop_text_file(tmp_path / "x.txt", "deterministic content\n")
        entry = repo.add_reference(
            src, title="t", description="d", added_by="me"
        )
        # SHA-256 of "deterministic content\n"
        import hashlib

        expected = hashlib.sha256(b"deterministic content\n").hexdigest()
        assert entry.hash_sha256 == expected

    def test_duplicate_filename_rejected(self, repo, tmp_path):
        src = _drop_text_file(tmp_path / "x.txt")
        repo.add_reference(src, title="t", description="d", added_by="me")
        with pytest.raises(EngagementRepoError, match="already exists"):
            repo.add_reference(src, title="t", description="d", added_by="me")

    def test_missing_source_file_rejected(self, repo, tmp_path):
        with pytest.raises(EngagementRepoError, match="not found"):
            repo.add_reference(
                tmp_path / "ghost.txt",
                title="t", description="d", added_by="me",
            )

    def test_unsupported_extension_rejected(self, repo, tmp_path):
        src = tmp_path / "diagram.vsdx"
        src.write_bytes(b"fake visio")
        with pytest.raises(ValueError, match="Unsupported"):
            repo.add_reference(src, title="t", description="d", added_by="me")


class TestListReferences:
    def test_empty(self, repo):
        assert repo.list_references() == []

    def test_lists_multiple_sorted_by_id(self, repo, tmp_path):
        for name in ["zebra", "alpha", "midpoint"]:
            src = _drop_text_file(tmp_path / f"{name}.txt", f"{name} content")
            repo.add_reference(
                src, title=name, description="...", added_by="me"
            )
        ids = [e.id for e in repo.list_references()]
        assert ids == ["alpha", "midpoint", "zebra"]

    def test_orphan_sidecar_ignored(self, repo):
        # Sidecar without a matching doc file = skipped (defensive)
        (repo.root / "06-references").mkdir(parents=True)
        (repo.root / "06-references" / "ghost.txt.meta.yaml").write_text(
            "id: ghost\ntitle: x\ndescription: x\ncontent_type: txt\n"
            "hash_sha256: " + "a" * 64 + "\nadded_at: 2026-05-23T14:00:00Z\n"
            "added_by: x\n",
            encoding="utf-8",
        )
        # No companion ghost.txt — list_references must skip it
        assert repo.list_references() == []


class TestReadReference:
    def test_round_trip_text(self, repo, tmp_path):
        src = _drop_text_file(tmp_path / "g.txt", "AUM = Assets Under Management.\n")
        repo.add_reference(src, title="t", description="d", added_by="me")
        out = repo.read_reference("g")
        assert "AUM = Assets Under Management" in out

    def test_unknown_doc_id_raises(self, repo):
        with pytest.raises(EngagementRepoError, match="not found"):
            repo.read_reference("doesnotexist")

    def test_csv_renders_as_table(self, repo, tmp_path):
        src = tmp_path / "stakeholders.csv"
        src.write_text("name,role\nAlex,Sales\nLisa,Compliance\n", encoding="utf-8")
        repo.add_reference(src, title="t", description="d", added_by="me")
        out = repo.read_reference("stakeholders")
        assert "| name | role |" in out
        assert "| Alex | Sales |" in out
