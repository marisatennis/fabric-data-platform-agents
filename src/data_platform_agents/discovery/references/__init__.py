"""Reference-document ingestion and reading.

Client-supplied reference docs (data dictionaries, ERDs, architecture docs,
schema dumps, sample reports) land under ``<engagement>/06-references/`` with
a sidecar ``<doc>.meta.yaml`` per file. Sub-agents call into
:class:`EngagementRepo` to ``list_references()`` and ``read_reference(doc_id)``
— no direct filesystem access.

ADO #55781. Used downstream by #55682 (extractor) for grounded citations:
:class:`ReferenceCitation` carries ``document_id`` + ``section`` + ``quote``.
"""

from __future__ import annotations

from . import readers
from .manifest import (
    ContentType,
    ReferenceManifestEntry,
    detect_content_type,
    read_sidecar,
    sidecar_path,
    write_sidecar,
)

__all__ = [
    "ContentType",
    "ReferenceManifestEntry",
    "detect_content_type",
    "read_sidecar",
    "readers",
    "sidecar_path",
    "write_sidecar",
]
