"""Versioned artifact stores for durable suite hand-offs (#60450)."""

from __future__ import annotations

import hashlib
import os
import re
import uuid
from datetime import UTC, datetime, timedelta
from enum import StrEnum
from pathlib import Path
from typing import Any, Protocol

from pydantic import BaseModel, ConfigDict, Field, TypeAdapter

from .knowledge import Authority

_CHUNK_SIZE = 1024 * 1024
_SCOPE_COMPONENT = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")


class RetentionClass(StrEnum):
    TRANSIENT = "transient"
    ENGAGEMENT = "engagement"
    AUDIT = "audit"


class ArtifactRef(BaseModel):
    """Stable reference to one immutable, typed artifact version."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    artifact_id: str
    artifact_type: str
    schema_version: str = "1"
    content_hash: str
    storage_uri: str
    object_path: str | None = None
    byte_length: int = Field(default=0, ge=0)
    chunk_size: int = Field(default=_CHUNK_SIZE, gt=0)
    chunk_hashes: list[str] = Field(default_factory=list)
    engagement_id: str
    run_id: str
    ticket_id: str | None = None
    producer_node: str
    created_at: datetime
    retention_class: RetentionClass = RetentionClass.ENGAGEMENT
    retain_until: datetime | None = None
    sensitivity: str = "internal"
    authority: Authority = Authority.ENGAGEMENT_ARTIFACT_STORE


class ArtifactStore(Protocol):
    """Storage boundary used by the graph; implementations contain no domain logic."""

    def put(
        self,
        value: Any,
        type_hint: Any,
        *,
        artifact_type: str,
        engagement_id: str,
        run_id: str,
        producer_node: str,
        ticket_id: str | None = None,
        retention_class: RetentionClass = RetentionClass.ENGAGEMENT,
        retention_days: int | None = None,
        sensitivity: str = "internal",
    ) -> ArtifactRef: ...

    def get(self, ref: ArtifactRef, type_hint: Any) -> Any: ...

    def read_range(
        self, ref: ArtifactRef, *, offset: int = 0, length: int | None = None
    ) -> bytes: ...

    def save_state(self, state: BaseModel) -> None: ...

    def load_state(self, engagement_id: str, run_id: str, state_type: Any) -> Any: ...


def _validate_scope(*values: str | None) -> None:
    for value in values:
        if value is not None and not _SCOPE_COMPONENT.fullmatch(value):
            raise ValueError(f"invalid artifact scope component: {value!r}")


def _validate_retention(
    retention_class: RetentionClass, retention_days: int | None
) -> None:
    if retention_days is not None and retention_days <= 0:
        raise ValueError("retention_days must be positive")
    if retention_class == RetentionClass.TRANSIENT and retention_days is None:
        raise ValueError("transient artifacts require retention_days")


def _chunks(payload: bytes, chunk_size: int = _CHUNK_SIZE) -> list[bytes]:
    return [payload[index : index + chunk_size] for index in range(0, len(payload), chunk_size)]


def _digest(payload: bytes) -> str:
    return f"sha256:{hashlib.sha256(payload).hexdigest()}"


def _reference(
    payload: bytes,
    *,
    artifact_type: str,
    engagement_id: str,
    run_id: str,
    producer_node: str,
    storage_uri: str,
    object_path: str,
    ticket_id: str | None,
    retention_class: RetentionClass,
    retention_days: int | None,
    sensitivity: str,
) -> ArtifactRef:
    _validate_retention(retention_class, retention_days)
    now = datetime.now(UTC)
    digest = _digest(payload)
    return ArtifactRef(
        artifact_id=f"{artifact_type}-{digest.removeprefix('sha256:')[:16]}",
        artifact_type=artifact_type,
        content_hash=digest,
        storage_uri=storage_uri,
        object_path=object_path,
        byte_length=len(payload),
        chunk_hashes=[_digest(chunk) for chunk in _chunks(payload)],
        engagement_id=engagement_id,
        run_id=run_id,
        ticket_id=ticket_id,
        producer_node=producer_node,
        created_at=now,
        retention_class=retention_class,
        retain_until=(now + timedelta(days=retention_days) if retention_days else None),
        sensitivity=sensitivity,
    )


def _verified_range(
    payload_reader: Any,
    ref: ArtifactRef,
    *,
    offset: int,
    length: int | None,
) -> bytes:
    if offset < 0 or length is not None and length < 0:
        raise ValueError("offset and length must be non-negative")
    end = ref.byte_length if length is None else min(ref.byte_length, offset + length)
    if offset >= end:
        return b""
    first_chunk = offset // ref.chunk_size
    last_chunk = (end - 1) // ref.chunk_size
    chunk_offset = first_chunk * ref.chunk_size
    read_end = min(ref.byte_length, (last_chunk + 1) * ref.chunk_size)
    payload = payload_reader(chunk_offset, read_end - chunk_offset)
    chunks = _chunks(payload, ref.chunk_size)
    expected = ref.chunk_hashes[first_chunk : last_chunk + 1]
    actual = [_digest(chunk) for chunk in chunks]
    if actual != expected:
        raise RuntimeError(f"artifact integrity failure for {ref.artifact_id}")
    return payload[offset - chunk_offset : end - chunk_offset]


class FileArtifactStore:
    """Atomic, content-addressed JSON storage for local/dev workflow runs."""

    def __init__(self, root: str | Path) -> None:
        self.root = Path(root)

    def put(
        self,
        value: Any,
        type_hint: Any,
        *,
        artifact_type: str,
        engagement_id: str,
        run_id: str,
        producer_node: str,
        ticket_id: str | None = None,
        retention_class: RetentionClass = RetentionClass.ENGAGEMENT,
        retention_days: int | None = None,
        sensitivity: str = "internal",
    ) -> ArtifactRef:
        _validate_scope(engagement_id, run_id, ticket_id)
        _validate_retention(retention_class, retention_days)
        payload = TypeAdapter(type_hint).dump_json(value)
        artifact_id = f"{artifact_type}-{hashlib.sha256(payload).hexdigest()[:16]}"
        object_path = f"{engagement_id}/{run_id}/artifacts/{artifact_id}.json"
        path = self.root / object_path
        path.parent.mkdir(parents=True, exist_ok=True)
        if path.exists():
            if path.read_bytes() != payload:
                raise RuntimeError(f"artifact hash collision at {path}")
        else:
            self._atomic_write(path, payload)
        return _reference(
            payload,
            artifact_type=artifact_type,
            engagement_id=engagement_id,
            run_id=run_id,
            producer_node=producer_node,
            storage_uri=str(path),
            object_path=object_path,
            ticket_id=ticket_id,
            retention_class=retention_class,
            retention_days=retention_days,
            sensitivity=sensitivity,
        )

    def get(self, ref: ArtifactRef, type_hint: Any) -> Any:
        payload = Path(ref.storage_uri).read_bytes()
        if _digest(payload) != ref.content_hash:
            raise RuntimeError(f"artifact integrity failure for {ref.artifact_id}")
        return TypeAdapter(type_hint).validate_json(payload)

    def read_range(
        self, ref: ArtifactRef, *, offset: int = 0, length: int | None = None
    ) -> bytes:
        path = Path(ref.storage_uri)
        return _verified_range(
            lambda start, size: self._read_file_range(path, start, size),
            ref,
            offset=offset,
            length=length,
        )

    @staticmethod
    def _read_file_range(path: Path, offset: int, length: int) -> bytes:
        with path.open("rb") as stream:
            stream.seek(offset)
            return stream.read(length)

    def save_state(self, state: BaseModel) -> None:
        path = self.state_path(state.engagement_id, state.run_id)  # type: ignore[attr-defined]
        path.parent.mkdir(parents=True, exist_ok=True)
        self._atomic_write(path, state.model_dump_json(indent=2).encode())

    def load_state(self, engagement_id: str, run_id: str, state_type: Any) -> Any:
        return state_type.model_validate_json(
            self.state_path(engagement_id, run_id).read_text(encoding="utf-8")
        )

    def state_path(self, engagement_id: str, run_id: str) -> Path:
        _validate_scope(engagement_id, run_id)
        return self.root / engagement_id / run_id / "state.json"

    @staticmethod
    def _atomic_write(path: Path, payload: bytes) -> None:
        temporary = path.with_name(f".{path.name}.{uuid.uuid4().hex}.tmp")
        temporary.write_bytes(payload)
        os.replace(temporary, path)


class DataLakeArtifactStore:
    """Distributed ADLS Gen2 adapter using an injected file-system client."""

    def __init__(self, file_system_client: Any, *, storage_uri_prefix: str) -> None:
        self.file_system_client = file_system_client
        self.storage_uri_prefix = storage_uri_prefix.rstrip("/")

    @classmethod
    def from_account_url(
        cls, *, account_url: str, file_system: str, credential: Any
    ) -> DataLakeArtifactStore:
        from azure.storage.filedatalake import DataLakeServiceClient

        service = DataLakeServiceClient(account_url=account_url, credential=credential)
        client = service.get_file_system_client(file_system)
        return cls(client, storage_uri_prefix=f"{account_url}/{file_system}")

    def put(
        self,
        value: Any,
        type_hint: Any,
        *,
        artifact_type: str,
        engagement_id: str,
        run_id: str,
        producer_node: str,
        ticket_id: str | None = None,
        retention_class: RetentionClass = RetentionClass.ENGAGEMENT,
        retention_days: int | None = None,
        sensitivity: str = "internal",
    ) -> ArtifactRef:
        _validate_scope(engagement_id, run_id, ticket_id)
        _validate_retention(retention_class, retention_days)
        payload = TypeAdapter(type_hint).dump_json(value)
        artifact_id = f"{artifact_type}-{hashlib.sha256(payload).hexdigest()[:16]}"
        object_path = f"{engagement_id}/{run_id}/artifacts/{artifact_id}.json"
        client = self.file_system_client.get_file_client(object_path)
        ref = _reference(
            payload,
            artifact_type=artifact_type,
            engagement_id=engagement_id,
            run_id=run_id,
            producer_node=producer_node,
            storage_uri=f"{self.storage_uri_prefix}/{object_path}",
            object_path=object_path,
            ticket_id=ticket_id,
            retention_class=retention_class,
            retention_days=retention_days,
            sensitivity=sensitivity,
        )
        try:
            existing = client.download_file().readall()
        except Exception as exc:
            if getattr(exc, "status_code", None) != 404:
                raise
            try:
                client.upload_data(
                    payload,
                    overwrite=False,
                    metadata={
                        "content_hash": ref.content_hash.removeprefix("sha256:"),
                        "engagement_id": engagement_id,
                        "run_id": run_id,
                        "ticket_id": ticket_id or "",
                        "retention_class": retention_class.value,
                        "sensitivity": sensitivity,
                    },
                )
            except Exception as conflict:
                if getattr(conflict, "status_code", None) not in {409, 412}:
                    raise
                existing = client.download_file().readall()
                if existing != payload:
                    raise RuntimeError(
                        f"concurrent artifact collision at {object_path}"
                    ) from conflict
        else:
            if existing != payload:
                raise RuntimeError(f"artifact hash collision at {object_path}")
        if ref.retain_until is not None:
            client.set_file_expiry("Absolute", ref.retain_until)
        return ref

    def get(self, ref: ArtifactRef, type_hint: Any) -> Any:
        payload = self._client(ref).download_file().readall()
        if _digest(payload) != ref.content_hash:
            raise RuntimeError(f"artifact integrity failure for {ref.artifact_id}")
        return TypeAdapter(type_hint).validate_json(payload)

    def read_range(
        self, ref: ArtifactRef, *, offset: int = 0, length: int | None = None
    ) -> bytes:
        client = self._client(ref)
        return _verified_range(
            lambda start, size: client.download_file(offset=start, length=size).readall(),
            ref,
            offset=offset,
            length=length,
        )

    def save_state(self, state: BaseModel) -> None:
        _validate_scope(state.engagement_id, state.run_id)  # type: ignore[attr-defined]
        path = f"{state.engagement_id}/{state.run_id}/state.json"  # type: ignore[attr-defined]
        self.file_system_client.get_file_client(path).upload_data(
            state.model_dump_json(indent=2).encode(), overwrite=True
        )

    def load_state(self, engagement_id: str, run_id: str, state_type: Any) -> Any:
        _validate_scope(engagement_id, run_id)
        path = f"{engagement_id}/{run_id}/state.json"
        payload = self.file_system_client.get_file_client(path).download_file().readall()
        return state_type.model_validate_json(payload)

    def _client(self, ref: ArtifactRef) -> Any:
        if not ref.object_path:
            raise ValueError("distributed artifact reference has no object_path")
        return self.file_system_client.get_file_client(ref.object_path)
