"""Tests for the append-only write log."""

from __future__ import annotations

import json

import pytest

from data_platform_agents.discovery.repo.writelog import (
    WriteEntry,
    WriteLog,
    now_utc,
    sha256_text,
)


class TestWriteLog:
    def test_empty_log_returns_empty_list(self, tmp_path):
        log = WriteLog(tmp_path)
        assert log.read() == []
        assert not log.path.exists()

    def test_append_creates_file_and_parents(self, tmp_path):
        log = WriteLog(tmp_path)
        entry = WriteEntry(
            timestamp=now_utc(),
            artifact_type="catalog",
            artifact_path="02-requirements/requirements-catalog.yaml",
            writer="catalog_maintainer",
            prompt_version="v1",
        )
        log.append(entry)
        assert log.path.exists()
        # .engagement/ created automatically
        assert log.path.parent.name == ".engagement"

    def test_append_then_read_roundtrip(self, tmp_path):
        log = WriteLog(tmp_path)
        a = WriteEntry(
            timestamp=now_utc(),
            artifact_type="decision",
            artifact_path="03-decisions/records/D-0001-x.md",
            writer="decision_tracker",
            prompt_version="v1",
            input_hashes=["abc123"],
        )
        b = WriteEntry(
            timestamp=now_utc(),
            artifact_type="catalog",
            artifact_path="02-requirements/requirements-catalog.yaml",
            writer="catalog_maintainer",
            prompt_version="v2",
        )
        log.append(a)
        log.append(b)
        entries = log.read()
        assert len(entries) == 2
        assert entries[0].writer == "decision_tracker"
        assert entries[0].input_hashes == ["abc123"]
        assert entries[1].writer == "catalog_maintainer"

    def test_append_only_format_is_jsonl(self, tmp_path):
        log = WriteLog(tmp_path)
        log.append(
            WriteEntry(
                timestamp=now_utc(),
                artifact_type="catalog",
                artifact_path="x.yaml",
                writer="w",
            )
        )
        raw = log.path.read_text()
        # Exactly one line, one valid JSON object, trailing newline
        lines = raw.splitlines()
        assert len(lines) == 1
        obj = json.loads(lines[0])
        assert obj["writer"] == "w"
        assert raw.endswith("\n")

    def test_for_artifact_filters(self, tmp_path):
        log = WriteLog(tmp_path)
        log.append(
            WriteEntry(
                timestamp=now_utc(),
                artifact_type="catalog",
                artifact_path="a.yaml",
                writer="w1",
            )
        )
        log.append(
            WriteEntry(
                timestamp=now_utc(),
                artifact_type="catalog",
                artifact_path="b.yaml",
                writer="w2",
            )
        )
        log.append(
            WriteEntry(
                timestamp=now_utc(),
                artifact_type="catalog",
                artifact_path="a.yaml",
                writer="w3",
            )
        )
        a_entries = log.for_artifact("a.yaml")
        assert [e.writer for e in a_entries] == ["w1", "w3"]

    def test_blank_lines_in_log_are_skipped(self, tmp_path):
        log = WriteLog(tmp_path)
        log.path.parent.mkdir()
        log.path.write_text(
            '{"timestamp":"2026-05-15T10:00:00+00:00","artifact_type":"catalog",'
            '"artifact_path":"x","writer":"w"}\n\n\n'
        )
        entries = log.read()
        assert len(entries) == 1


class TestSha256Text:
    def test_known_hash(self):
        # echo -n "hello" | shasum -a 256
        assert (
            sha256_text("hello")
            == "2cf24dba5fb0a30e26e83b2ac5b9e29e1b161e5c1fa7425e73043362938b9824"
        )

    def test_unicode(self):
        # Just confirm it doesn't crash and produces a 64-char hex digest
        h = sha256_text("Confirmed — primary adviser only.")
        assert len(h) == 64
        assert all(c in "0123456789abcdef" for c in h)
