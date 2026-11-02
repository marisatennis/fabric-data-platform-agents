"""Governed, engagement-scoped registry of authoritative documents (#60434).

The registry stores metadata and policy evidence only.  Document bytes remain
in SharePoint and are retrieved by a permission-aware adapter when needed.
"""

from __future__ import annotations

import os
import re
import uuid
from pathlib import Path, PurePosixPath
from typing import Protocol

from pydantic import BaseModel, ConfigDict, Field, model_validator

from .knowledge import Authority, KnowledgeKind, KnowledgeRef

_IDENTIFIER = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:-]{0,255}$")


class DocumentLocation(BaseModel):
    """Stable SharePoint container coordinates, independent of display names."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    site_id: str = Field(min_length=1)
    library_id: str = Field(min_length=1)
    folder_path: str = ""

    @model_validator(mode="after")
    def validate_location(self) -> DocumentLocation:
        for label, value in (("site_id", self.site_id), ("library_id", self.library_id)):
            if not _IDENTIFIER.fullmatch(value):
                raise ValueError(f"invalid SharePoint {label}: {value!r}")
        path = PurePosixPath(self.folder_path)
        if path.is_absolute() or ".." in path.parts:
            raise ValueError("folder_path must be a relative SharePoint path without '..'")
        return self

    def contains(self, candidate: DocumentLocation) -> bool:
        """Return whether *candidate* is at or below this allowlisted folder."""

        if (self.site_id, self.library_id) != (candidate.site_id, candidate.library_id):
            return False
        allowed = PurePosixPath(self.folder_path).parts
        actual = PurePosixPath(candidate.folder_path).parts
        return actual[: len(allowed)] == allowed


class DocumentAccessPolicy(BaseModel):
    """Versioned engagement policy captured with every registry record."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    policy_id: str = Field(min_length=1)
    policy_version: str = Field(min_length=1)
    engagement_id: str = Field(min_length=1)
    allowed_locations: tuple[DocumentLocation, ...] = Field(min_length=1)
    allowed_classifications: frozenset[str] = Field(min_length=1)


class GovernedDocument(BaseModel):
    """One immutable SharePoint document version admitted by policy."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    source: KnowledgeRef
    etag: str = Field(min_length=1)
    location: DocumentLocation
    classification: str = Field(min_length=1)
    policy: DocumentAccessPolicy

    @model_validator(mode="after")
    def enforce_governance(self) -> GovernedDocument:
        if self.source.authority != Authority.SHAREPOINT:
            raise ValueError("governed documents must remain authoritative in SharePoint")
        if self.source.kind != KnowledgeKind.DOCUMENT:
            raise ValueError("registry source must be document knowledge")
        if self.source.version_id != self.etag:
            raise ValueError("document version_id must equal the recorded ETag")
        if self.source.engagement_id != self.policy.engagement_id:
            raise ValueError("document and access policy must belong to the same engagement")
        if self.classification not in self.policy.allowed_classifications:
            raise ValueError(
                f"classification {self.classification!r} is not allowed by policy"
            )
        if not any(location.contains(self.location) for location in self.policy.allowed_locations):
            raise ValueError("document location is outside the engagement allowlist")
        return self

    @property
    def registry_key(self) -> str:
        return f"{self.source.stable_id}@{self.etag}"


class DocumentRegistrySnapshot(BaseModel):
    """Serializable registry state suitable for a durable artifact store."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    schema_version: str = "1"
    engagement_id: str = Field(min_length=1)
    documents: tuple[GovernedDocument, ...] = ()

    @model_validator(mode="after")
    def enforce_scope_and_uniqueness(self) -> DocumentRegistrySnapshot:
        keys: set[str] = set()
        for document in self.documents:
            if document.source.engagement_id != self.engagement_id:
                raise ValueError("registry snapshot cannot cross engagement boundaries")
            if document.registry_key in keys:
                raise ValueError(f"duplicate document version: {document.registry_key}")
            keys.add(document.registry_key)
        return self


class DocumentRegistry(Protocol):
    """Persistence boundary for governed document metadata."""

    def register(self, document: GovernedDocument) -> GovernedDocument: ...

    def get(self, engagement_id: str, stable_id: str, etag: str) -> GovernedDocument: ...

    def list(self, engagement_id: str) -> tuple[GovernedDocument, ...]: ...


class FileDocumentRegistry:
    """Atomic local/dev registry with explicit engagement-scoped access."""

    def __init__(self, root: str | Path) -> None:
        self.root = Path(root)

    def register(self, document: GovernedDocument) -> GovernedDocument:
        engagement_id = document.source.engagement_id
        snapshot = self._load_or_empty(engagement_id)
        by_key = {item.registry_key: item for item in snapshot.documents}
        existing = by_key.get(document.registry_key)
        if existing is not None:
            if existing != document:
                raise RuntimeError(
                    f"conflicting registry metadata for {document.registry_key}"
                )
            return existing
        by_key[document.registry_key] = document
        updated = snapshot.model_copy(
            update={"documents": tuple(by_key[key] for key in sorted(by_key))}
        )
        self._write(updated)
        return document

    def get(self, engagement_id: str, stable_id: str, etag: str) -> GovernedDocument:
        self._validate_identifier("engagement_id", engagement_id)
        key = f"{stable_id}@{etag}"
        for document in self._load_or_empty(engagement_id).documents:
            if document.registry_key == key:
                return document
        raise KeyError(f"document version is not registered for engagement {engagement_id!r}")

    def list(self, engagement_id: str) -> tuple[GovernedDocument, ...]:
        self._validate_identifier("engagement_id", engagement_id)
        return self._load_or_empty(engagement_id).documents

    def _load_or_empty(self, engagement_id: str) -> DocumentRegistrySnapshot:
        path = self._path(engagement_id)
        if not path.exists():
            return DocumentRegistrySnapshot(engagement_id=engagement_id)
        snapshot = DocumentRegistrySnapshot.model_validate_json(path.read_bytes())
        if snapshot.engagement_id != engagement_id:
            raise RuntimeError("registry file scope does not match requested engagement")
        return snapshot

    def _write(self, snapshot: DocumentRegistrySnapshot) -> None:
        path = self._path(snapshot.engagement_id)
        path.parent.mkdir(parents=True, exist_ok=True)
        temporary = path.with_name(f".{path.name}.{uuid.uuid4().hex}.tmp")
        temporary.write_bytes(snapshot.model_dump_json(indent=2).encode())
        os.replace(temporary, path)

    def _path(self, engagement_id: str) -> Path:
        self._validate_identifier("engagement_id", engagement_id)
        return self.root / engagement_id / "document-registry.json"

    @staticmethod
    def _validate_identifier(label: str, value: str) -> None:
        if not _IDENTIFIER.fullmatch(value):
            raise ValueError(f"invalid {label}: {value!r}")
