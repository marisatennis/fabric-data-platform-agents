"""Reference-document manifest — sidecar .meta.yaml per doc.

Every file under ``06-references/`` carries a paired ``<filename>.meta.yaml``
that captures who supplied it, what it contains in a sentence, when it was
added, and its content hash. The extractor sub-agent reads the manifest to
decide which reference doc is worth pulling into context.

Sidecar layout::

    id: data-dictionary-v3
    title: "Meridian Data Dictionary v3"
    description: "Authoritative business glossary; defines AUM, FUM, NAV…"
    content_type: docx
    classification: internal
    hash_sha256: "abc123…"
    added_at: 2026-05-23T14:00:00Z
    added_by: "Maria Barragan (Delivery Partner)"
    source: "Lisa Chen via email 2026-05-22"
"""

from __future__ import annotations

from datetime import datetime
from pathlib import Path
from typing import Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field

from ..schemas import DataClassification

#: Supported content types in v1. Images / Visio / PowerPoint deliberately
#: skipped — clients export to PDF first if they need the agent to read them.
ContentType = Literal["docx", "xlsx", "pdf", "csv", "txt"]

#: Extension → content_type mapping.
_EXTENSION_MAP: dict[str, ContentType] = {
    ".docx": "docx",
    ".xlsx": "xlsx",
    ".pdf": "pdf",
    ".csv": "csv",
    ".txt": "txt",
    ".md": "txt",
}


class ReferenceManifestEntry(BaseModel):
    """One sidecar manifest entry."""

    model_config = ConfigDict(extra="ignore", str_strip_whitespace=True)

    id: str = Field(min_length=1, description="Filename stem; the doc_id")
    title: str = Field(min_length=1)
    description: str = Field(min_length=1, max_length=500)
    content_type: ContentType
    classification: DataClassification | None = None
    hash_sha256: str = Field(min_length=64, max_length=64)
    added_at: datetime
    added_by: str = Field(min_length=1)
    source: str | None = Field(
        default=None,
        description="How the doc was received — 'Lisa via email 2026-05-22', etc.",
    )


def detect_content_type(file_path: Path) -> ContentType:
    """Map a file extension to a supported content type. Raises on unknown."""
    suffix = file_path.suffix.lower()
    if suffix not in _EXTENSION_MAP:
        raise ValueError(
            f"Unsupported file extension {suffix!r} for {file_path.name}. "
            f"Supported: {sorted(_EXTENSION_MAP)}"
        )
    return _EXTENSION_MAP[suffix]


def sidecar_path(doc_path: Path) -> Path:
    """The .meta.yaml sidecar that pairs with ``doc_path``."""
    return doc_path.with_suffix(doc_path.suffix + ".meta.yaml")


def write_sidecar(doc_path: Path, entry: ReferenceManifestEntry) -> Path:
    path = sidecar_path(doc_path)
    data = entry.model_dump(mode="json", exclude_none=True)
    path.write_text(
        yaml.safe_dump(data, sort_keys=False, default_flow_style=False),
        encoding="utf-8",
    )
    return path


def read_sidecar(doc_path: Path) -> ReferenceManifestEntry:
    path = sidecar_path(doc_path)
    if not path.exists():
        raise FileNotFoundError(f"No manifest sidecar at {path}")
    data = yaml.safe_load(path.read_text(encoding="utf-8"))
    return ReferenceManifestEntry.model_validate(data)
