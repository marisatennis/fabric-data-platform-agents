"""Governed engagement document registry tests (#60434)."""

from __future__ import annotations

import hashlib

import pytest
from pydantic import ValidationError

from data_platform_agents.engagement import (
    Authority,
    DocumentAccessPolicy,
    DocumentLocation,
    FileDocumentRegistry,
    GovernedDocument,
    KnowledgeKind,
    KnowledgeRef,
)


def _document(
    *,
    engagement_id: str = "meridian",
    site_id: str = "site-1",
    library_id: str = "library-1",
    folder_path: str = "engagement/evidence",
    classification: str = "confidential",
    etag: str = '"etag-7"',
) -> GovernedDocument:
    digest = hashlib.sha256(b"Revenue must reconcile daily.").hexdigest()
    location = DocumentLocation(
        site_id=site_id,
        library_id=library_id,
        folder_path=folder_path,
    )
    policy = DocumentAccessPolicy(
        policy_id="meridian-documents",
        policy_version="3",
        engagement_id=engagement_id,
        allowed_locations=(
            DocumentLocation(
                site_id="site-1",
                library_id="library-1",
                folder_path="engagement",
            ),
        ),
        allowed_classifications=frozenset({"internal", "confidential"}),
    )
    return GovernedDocument(
        source=KnowledgeRef(
            authority=Authority.SHAREPOINT,
            kind=KnowledgeKind.DOCUMENT,
            stable_id="document-42",
            version_id=etag,
            content_hash=f"sha256:{digest}",
            source_uri=(
                "https://tenant.sharepoint.com/sites/meridian/"
                "Shared%20Documents/engagement/evidence/revenue.docx"
            ),
            engagement_id=engagement_id,
        ),
        etag=etag,
        location=location,
        classification=classification,
        policy=policy,
    )


def test_registry_records_governed_metadata_and_round_trips(tmp_path):
    registry = FileDocumentRegistry(tmp_path)
    document = _document()

    registered = registry.register(document)
    loaded = registry.get("meridian", "document-42", '"etag-7"')

    assert loaded == registered
    assert loaded.source.source_uri.startswith("https://tenant.sharepoint.com/")
    assert loaded.source.content_hash.startswith("sha256:")
    assert loaded.etag == '"etag-7"'
    assert loaded.classification == "confidential"
    assert loaded.policy.policy_id == "meridian-documents"
    assert loaded.policy.policy_version == "3"


def test_registration_is_idempotent_but_conflicting_metadata_is_rejected(tmp_path):
    registry = FileDocumentRegistry(tmp_path)
    document = _document()
    registry.register(document)
    assert registry.register(document) == document

    conflicting = document.model_copy(update={"classification": "internal"})
    with pytest.raises(RuntimeError, match="conflicting registry metadata"):
        registry.register(conflicting)


@pytest.mark.parametrize(
    "changes,match",
    [
        ({"site_id": "site-2"}, "outside the engagement allowlist"),
        ({"library_id": "library-2"}, "outside the engagement allowlist"),
        ({"folder_path": "another-client/evidence"}, "outside the engagement allowlist"),
        ({"classification": "restricted"}, "not allowed by policy"),
    ],
)
def test_policy_denies_non_allowlisted_documents(changes, match):
    with pytest.raises(ValidationError, match=match):
        _document(**changes)


def test_folder_traversal_is_rejected_before_allowlist_matching():
    with pytest.raises(ValidationError, match="without '..'"):
        DocumentLocation(
            site_id="site-1",
            library_id="library-1",
            folder_path="engagement/../another-client",
        )


def test_cross_engagement_lookup_is_denied(tmp_path):
    registry = FileDocumentRegistry(tmp_path)
    registry.register(_document())

    with pytest.raises(KeyError, match="not registered for engagement"):
        registry.get("another-client", "document-42", '"etag-7"')
    assert registry.list("another-client") == ()


def test_document_and_policy_cannot_cross_engagement_boundaries():
    document = _document()
    foreign_source = document.source.model_copy(update={"engagement_id": "other-client"})

    with pytest.raises(ValidationError, match="same engagement"):
        GovernedDocument(
            source=foreign_source,
            etag=document.etag,
            location=document.location,
            classification=document.classification,
            policy=document.policy,
        )


def test_etag_is_the_knowledge_version():
    document = _document()
    with pytest.raises(ValidationError, match="must equal the recorded ETag"):
        GovernedDocument(
            source=document.source,
            etag='"different"',
            location=document.location,
            classification=document.classification,
            policy=document.policy,
        )
