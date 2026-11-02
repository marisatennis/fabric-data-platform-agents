"""Authority, citation and provenance contract tests (#60433)."""

from __future__ import annotations

import hashlib

import pytest
from pydantic import ValidationError

from data_platform_agents.engagement import (
    Authority,
    CitationRef,
    DerivedProjection,
    KnowledgeKind,
    KnowledgeRef,
    ProvenanceLink,
)


def _hash(value: str) -> str:
    return f"sha256:{hashlib.sha256(value.encode()).hexdigest()}"


def _ref(
    authority: Authority,
    kind: KnowledgeKind,
    stable_id: str,
    version: str,
) -> KnowledgeRef:
    return KnowledgeRef(
        authority=authority,
        kind=kind,
        stable_id=stable_id,
        version_id=version,
        content_hash=_hash(f"{stable_id}:{version}"),
        source_uri=f"urn:{authority.value}:{stable_id}:{version}",
        engagement_id="meridian",
    )


def test_authority_is_assigned_by_record_kind():
    assert _ref(Authority.SHAREPOINT, KnowledgeKind.DOCUMENT, "doc-1", "etag-7")
    assert _ref(Authority.GIT, KnowledgeKind.CODE, "mapping.yaml", "abc123")
    assert _ref(Authority.FABRIC, KnowledgeKind.EXECUTION, "job-1", "attempt-2")
    assert _ref(Authority.AZURE_DEVOPS, KnowledgeKind.PULL_REQUEST, "pr-42", "rev-3")
    assert _ref(Authority.WORKFLOW_STORE, KnowledgeKind.WORKFLOW_STATE, "run-1", "v4")

    with pytest.raises(ValidationError, match="not authoritative"):
        _ref(Authority.SHAREPOINT, KnowledgeKind.EXECUTION, "job-1", "attempt-2")


def test_citation_is_bound_to_document_version_excerpt_and_permission():
    source = _ref(Authority.SHAREPOINT, KnowledgeKind.DOCUMENT, "doc-1", "etag-7")
    citation = CitationRef.from_excerpt(
        source=source,
        locator="page=3#paragraph=8",
        excerpt="Revenue must reconcile daily.",
        permission_context="engagement:meridian;actor:user-7",
    )

    assert citation.source.identity == "sharepoint:doc-1@etag-7"
    assert citation.excerpt_hash == _hash("Revenue must reconcile daily.")


def test_hash_bound_lineage_connects_evidence_to_pull_request():
    evidence = _ref(Authority.SHAREPOINT, KnowledgeKind.DOCUMENT, "doc-1", "etag-7")
    mapping = _ref(
        Authority.ENGAGEMENT_ARTIFACT_STORE,
        KnowledgeKind.ARTIFACT,
        "mapping-package-1",
        "1.0",
    )
    pull_request = _ref(
        Authority.AZURE_DEVOPS, KnowledgeKind.PULL_REQUEST, "pr-42", "rev-3"
    )

    extracted = ProvenanceLink(
        relation="derived-mapping-from-evidence",
        sources=[evidence],
        target=mapping,
        producer_node="create_mappings",
    )
    published = ProvenanceLink(
        relation="published-artifact-in-pr",
        sources=[mapping],
        target=pull_request,
        producer_node="publish_pull_request",
    )

    assert extracted.target.content_hash == published.sources[0].content_hash
    assert published.target.stable_id == "pr-42"


def test_search_and_relationship_records_are_rebuildable_not_authoritative():
    source = _ref(Authority.SHAREPOINT, KnowledgeKind.DOCUMENT, "doc-1", "etag-7")
    projection_ref = _ref(
        Authority.DERIVED_PROJECTION,
        KnowledgeKind.SEARCH_RECORD,
        "search-doc-1",
        "index-v4",
    )
    projection = DerivedProjection(
        projection=projection_ref,
        source_identities=[source.identity],
        source_hashes=[source.content_hash],
    )

    assert projection.rebuildable
    with pytest.raises(ValidationError, match="must be rebuildable"):
        DerivedProjection(
            projection=projection_ref,
            source_identities=[source.identity],
            source_hashes=[source.content_hash],
            rebuildable=False,
        )


def test_provenance_cannot_cross_engagement_boundaries():
    source = _ref(Authority.SHAREPOINT, KnowledgeKind.DOCUMENT, "doc-1", "etag-7")
    target = _ref(
        Authority.ENGAGEMENT_ARTIFACT_STORE,
        KnowledgeKind.ARTIFACT,
        "mapping-package-1",
        "1.0",
    ).model_copy(update={"engagement_id": "another-client"})

    with pytest.raises(ValidationError, match="cannot cross engagement"):
        ProvenanceLink(
            relation="invalid",
            sources=[source],
            target=target,
            producer_node="test",
        )
