"""Tests for the reference-document manifest."""

from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path

import pytest

from data_platform_agents.discovery.references.manifest import (
    ReferenceManifestEntry,
    detect_content_type,
    read_sidecar,
    sidecar_path,
    write_sidecar,
)


class TestDetectContentType:
    @pytest.mark.parametrize(
        "filename,expected",
        [
            ("data-dict.docx", "docx"),
            ("schemas.XLSX", "xlsx"),  # case-insensitive
            ("architecture.pdf", "pdf"),
            ("sample.csv", "csv"),
            ("notes.txt", "txt"),
            ("README.md", "txt"),  # markdown → txt for the reader
        ],
    )
    def test_known_extensions(self, filename, expected):
        assert detect_content_type(Path(filename)) == expected

    def test_unknown_extension_raises(self):
        with pytest.raises(ValueError, match="Unsupported"):
            detect_content_type(Path("diagram.vsdx"))


class TestSidecarRoundTrip:
    def test_write_then_read(self, tmp_path):
        doc = tmp_path / "data-dict.docx"
        doc.write_bytes(b"fake docx bytes")
        entry = ReferenceManifestEntry(
            id="data-dict",
            title="Data Dictionary v3",
            description="Authoritative business glossary",
            content_type="docx",
            classification="internal",
            hash_sha256="a" * 64,
            added_at=datetime(2026, 5, 23, 14, 0, tzinfo=timezone.utc),
            added_by="Maria Barragan",
            source="Lisa via email",
        )
        write_sidecar(doc, entry)
        read = read_sidecar(doc)
        assert read == entry

    def test_sidecar_path_appends_meta_yaml(self):
        assert (
            sidecar_path(Path("/x/y/data-dict.docx"))
            == Path("/x/y/data-dict.docx.meta.yaml")
        )

    def test_read_missing_sidecar_raises(self, tmp_path):
        doc = tmp_path / "missing.docx"
        with pytest.raises(FileNotFoundError):
            read_sidecar(doc)

    def test_validation_too_short_hash_rejected(self):
        with pytest.raises(Exception):
            ReferenceManifestEntry(
                id="x",
                title="x",
                description="x",
                content_type="docx",
                hash_sha256="abc",  # too short
                added_at=datetime.now(timezone.utc),
                added_by="x",
            )
