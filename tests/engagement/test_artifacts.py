"""Artifact store contract tests (#60450)."""

from __future__ import annotations

import hashlib
from datetime import UTC, datetime

import pytest
from pydantic import BaseModel

from data_platform_agents.engagement import (
    DataLakeArtifactStore,
    FileArtifactStore,
    RetentionClass,
)


class _State(BaseModel):
    engagement_id: str
    run_id: str
    value: str


class _NotFoundError(Exception):
    status_code = 404


class _ConflictError(Exception):
    status_code = 409


class _Download:
    def __init__(self, payload: bytes):
        self.payload = payload

    def readall(self):
        return self.payload


class _FileClient:
    def __init__(self):
        self.payload: bytes | None = None
        self.downloads: list[tuple[int | None, int | None]] = []
        self.metadata: dict[str, str] = {}
        self.expiry: tuple[str, datetime] | None = None
        self.conflict_once = False

    def download_file(self, offset=None, length=None):
        if self.payload is None:
            raise _NotFoundError()
        self.downloads.append((offset, length))
        start = offset or 0
        end = None if length is None else start + length
        return _Download(self.payload[start:end])

    def upload_data(self, payload, overwrite=False, metadata=None):
        if self.payload is not None and not overwrite:
            raise RuntimeError("already exists")
        self.payload = bytes(payload)
        self.metadata = metadata or {}
        if self.conflict_once:
            self.conflict_once = False
            raise _ConflictError()

    def set_file_expiry(self, option, expires_on):
        self.expiry = (option, expires_on)


class _FileSystemClient:
    def __init__(self):
        self.files: dict[str, _FileClient] = {}

    def get_file_client(self, path):
        return self.files.setdefault(path, _FileClient())


def _put(store, value="payload"):
    return store.put(
        value,
        str,
        artifact_type="test-document",
        engagement_id="eng-1",
        run_id="run-1",
        ticket_id="60450",
        producer_node="test",
        retention_class=RetentionClass.AUDIT,
        retention_days=365,
        sensitivity="confidential",
    )


def test_file_store_records_scope_retention_and_content_integrity(tmp_path):
    store = FileArtifactStore(tmp_path)
    before = datetime.now(UTC)
    ref = _put(store)

    assert store.get(ref, str) == "payload"
    assert ref.ticket_id == "60450"
    assert ref.retention_class == RetentionClass.AUDIT
    assert ref.retain_until is not None and ref.retain_until > before
    assert ref.byte_length > 0
    assert ref.chunk_hashes

    path = tmp_path / (ref.object_path or "")
    path.write_bytes(b"tampered")
    with pytest.raises(RuntimeError, match="integrity failure"):
        store.get(ref, str)


def test_file_store_rejects_scope_path_traversal(tmp_path):
    store = FileArtifactStore(tmp_path)
    with pytest.raises(ValueError, match="scope component"):
        store.put(
            "x",
            str,
            artifact_type="test",
            engagement_id="../other",
            run_id="run-1",
            producer_node="test",
        )


def test_transient_artifact_requires_an_explicit_expiry(tmp_path):
    with pytest.raises(ValueError, match="require retention_days"):
        FileArtifactStore(tmp_path).put(
            "x",
            str,
            artifact_type="scratch",
            engagement_id="eng-1",
            run_id="run-1",
            producer_node="test",
            retention_class=RetentionClass.TRANSIENT,
        )


def test_selective_read_fetches_and_verifies_only_covering_chunks(tmp_path):
    store = FileArtifactStore(tmp_path)
    ref = _put(store, "a" * (1024 * 1024 + 100))
    raw = (tmp_path / (ref.object_path or "")).read_bytes()

    assert store.read_range(ref, offset=1024 * 1024 - 10, length=30) == raw[
        1024 * 1024 - 10 : 1024 * 1024 + 20
    ]


def test_data_lake_store_is_immutable_and_uses_range_downloads():
    filesystem = _FileSystemClient()
    store = DataLakeArtifactStore(
        filesystem, storage_uri_prefix="https://account.dfs.core.windows.net/artifacts"
    )
    ref = _put(store, "a" * (1024 * 1024 + 100))

    assert store.get(ref, str).startswith("a")
    data = store.read_range(ref, offset=1024 * 1024 + 5, length=10)
    assert data == b"a" * 10
    client = filesystem.get_file_client(ref.object_path)
    assert (1024 * 1024, ref.byte_length - 1024 * 1024) in client.downloads
    assert client.metadata["ticket_id"] == "60450"
    assert client.metadata["content_hash"] == ref.content_hash.removeprefix("sha256:")
    assert client.expiry == ("Absolute", ref.retain_until)

    repeated = _put(store, "a" * (1024 * 1024 + 100))
    assert repeated.content_hash == ref.content_hash


def test_data_lake_store_accepts_same_payload_from_a_concurrent_writer():
    filesystem = _FileSystemClient()
    store = DataLakeArtifactStore(filesystem, storage_uri_prefix="adls://artifacts")
    payload = "concurrent"
    raw = b'"concurrent"'
    path = (
        "eng-1/run-1/artifacts/test-document-"
        + hashlib.sha256(raw).hexdigest()[:16]
        + ".json"
    )
    client = filesystem.get_file_client(path)
    client.conflict_once = True

    ref = _put(store, payload)

    assert store.get(ref, str) == payload
    assert client.payload == raw


def test_data_lake_store_persists_routing_state():
    store = DataLakeArtifactStore(_FileSystemClient(), storage_uri_prefix="adls://artifacts")
    state = _State(engagement_id="eng-1", run_id="run-1", value="durable")
    store.save_state(state)

    assert store.load_state("eng-1", "run-1", _State) == state
