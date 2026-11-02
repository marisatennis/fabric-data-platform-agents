"""Framework-compatible scoped knowledge tool tests (#60437)."""

import hashlib

import pytest
from pydantic import ValidationError

from data_platform_agents.engagement import (
    ApprovedDecision,
    Authority,
    CitationRef,
    CitationResolutionRequest,
    CitedExcerptRequest,
    DocumentSearchMatch,
    DocumentSearchRequest,
    KnowledgeKind,
    KnowledgeRef,
    KnowledgeToolContext,
    MappingPrecedent,
    PermissionMode,
    RepositoryQuery,
    ScopedKnowledgeTools,
    SharePointAccessContext,
    SnapshotKnowledgeRepository,
)


def _hash(value):
    return f"sha256:{hashlib.sha256(value.encode()).hexdigest()}"


def _source(engagement="meridian"):
    return KnowledgeRef(
        authority=Authority.SHAREPOINT,
        kind=KnowledgeKind.DOCUMENT,
        stable_id="doc-1",
        version_id='"e1"',
        content_hash=_hash("document"),
        source_uri="https://tenant.sharepoint.com/doc-1",
        engagement_id=engagement,
    )


def _citation(engagement="meridian"):
    return CitationRef.from_excerpt(
        source=_source(engagement),
        locator="page=1",
        excerpt="Revenue",
        permission_context=f"engagement:{engagement};actor:user-1",
    )


class _Audit:
    def __init__(self):
        self.receipts = []

    def record(self, receipt):
        self.receipts.append(receipt)


class _Search:
    def __init__(self, results):
        self.results = results

    def search(self, request, context):
        return self.results


class _Registry:
    def __init__(self, document):
        self.document = document

    def get(self, engagement_id, stable_id, etag):
        return self.document


class _Retrieval:
    def __init__(self):
        self.calls = []

    def retrieve(self, query, access):
        self.calls.append((query, access))
        return "bounded-result"


class _Repository:
    def __init__(self, decisions=(), precedents=()):
        self.decisions = decisions
        self.precedents = precedents

    def approved_decisions(self, engagement_id, query, limit):
        return self.decisions

    def mapping_precedents(self, engagement_id, query, limit):
        return self.precedents


def _tools(*, search=(), document=None, decisions=(), precedents=()):
    audit = _Audit()
    retrieval = _Retrieval()
    tools = ScopedKnowledgeTools(
        search=_Search(search),
        retrieval=retrieval,
        registry=_Registry(document),
        repository=_Repository(decisions, precedents),
        audit=audit,
    )
    return tools, audit, retrieval


def _context(engagement="meridian"):
    return KnowledgeToolContext(
        engagement_id=engagement,
        actor_id="user-1",
        principals=frozenset({"group-finance"}),
    )


def test_document_search_is_bounded_cited_scoped_and_audited():
    match = DocumentSearchMatch(source=_source(), citation=_citation(), summary="Revenue")
    tools, audit, _ = _tools(search=(match,))
    results = tools.document_search(
        DocumentSearchRequest(query="revenue", collection_id="requirements"), _context()
    )
    assert results == (match,)
    assert audit.receipts[0].tool_name == "document_search"
    assert audit.receipts[0].read_only is True
    assert audit.receipts[0].citation_count == 1


def test_malformed_and_oversized_search_requests_fail_closed():
    with pytest.raises(ValidationError):
        DocumentSearchRequest.model_validate(
            {"query": "x", "collection_id": "requirements", "$filter": "true"}
        )
    with pytest.raises(ValidationError):
        DocumentSearchRequest(query="revenue", collection_id="requirements", limit=21)


def test_backend_cannot_exceed_limit_or_cross_engagement():
    matches = tuple(
        DocumentSearchMatch(source=_source(), citation=_citation(), summary=str(index))
        for index in range(2)
    )
    tools, audit, _ = _tools(search=matches)
    with pytest.raises(RuntimeError, match="exceeded"):
        tools.document_search(
            DocumentSearchRequest(query="revenue", collection_id="requirements", limit=1),
            _context(),
        )
    assert audit.receipts == []

    foreign = DocumentSearchMatch(
        source=_source("other"), citation=_citation("other"), summary="foreign"
    )
    tools, _, _ = _tools(search=(foreign,))
    with pytest.raises(PermissionError, match="cross engagement"):
        tools.document_search(
            DocumentSearchRequest(query="revenue", collection_id="requirements"), _context()
        )


def test_cited_excerpt_delegates_only_typed_bounded_query():
    tools, audit, retrieval = _tools()
    access = SharePointAccessContext(
        engagement_id="meridian",
        actor_id="user-1",
        permission_mode=PermissionMode.DELEGATED,
        granted_permissions=frozenset({"Files.Read"}),
        token="secret",
    )
    result = tools.cited_excerpt(
        CitedExcerptRequest(document_id="doc-1", etag='"e1"', offset=5, length=20),
        _context(),
        access,
    )
    assert result == "bounded-result"
    assert retrieval.calls[0][0].length == 20
    assert audit.receipts[0].tool_name == "cited_excerpt"


def test_citation_resolution_requires_exact_registered_version():
    registered_source = _source()

    class Document:
        source = registered_source

    tools, audit, _ = _tools(document=Document())
    citation = CitationRef.from_excerpt(
        source=registered_source,
        locator="page=1",
        excerpt="Revenue",
        permission_context="engagement:meridian;actor:user-1",
    )
    assert tools.resolve_citation(
        CitationResolutionRequest(citation=citation), _context()
    ).source == registered_source
    assert audit.receipts[0].tool_name == "citation_resolution"

    tools, _, _ = _tools(document=type("Document", (), {"source": _source("other")})())
    with pytest.raises(RuntimeError, match="registered source"):
        tools.resolve_citation(CitationResolutionRequest(citation=_citation()), _context())


def test_decision_and_precedent_reads_are_cited_scoped_and_audited():
    artifact = KnowledgeRef(
        authority=Authority.ENGAGEMENT_ARTIFACT_STORE,
        kind=KnowledgeKind.ARTIFACT,
        stable_id="decision-1",
        version_id="1",
        content_hash=_hash("decision"),
        source_uri="adls://engagement/decision-1",
        engagement_id="meridian",
    )
    decision = ApprovedDecision(
        decision_id="D-1", summary="Use daily grain", artifact=artifact, citations=(_citation(),)
    )
    precedent = MappingPrecedent(
        precedent_id="M-1", summary="Daily fact", mapping=artifact, citations=(_citation(),)
    )
    tools, audit, _ = _tools(decisions=(decision,), precedents=(precedent,))
    query = RepositoryQuery(query="daily grain")
    assert tools.approved_decisions(query, _context()) == (decision,)
    assert tools.mapping_precedents(query, _context()) == (precedent,)
    assert [receipt.tool_name for receipt in audit.receipts] == [
        "approved_decisions",
        "mapping_precedents",
    ]
    assert all(receipt.citation_count == 1 for receipt in audit.receipts)


def test_tool_allowlist_names_are_fixed_for_framework_nodes():
    assert ScopedKnowledgeTools.tool_names == {
        "document_search",
        "cited_excerpt",
        "citation_resolution",
        "approved_decisions",
        "mapping_precedents",
    }


def test_snapshot_repository_is_context_provider_ready_and_scope_trimmed():
    artifact = KnowledgeRef(
        authority=Authority.ENGAGEMENT_ARTIFACT_STORE,
        kind=KnowledgeKind.ARTIFACT,
        stable_id="decision-1",
        version_id="1",
        content_hash=_hash("decision"),
        source_uri="adls://meridian/decision-1",
        engagement_id="meridian",
    )
    decision = ApprovedDecision(
        decision_id="D-1", summary="Use daily grain", artifact=artifact, citations=(_citation(),)
    )
    repository = SnapshotKnowledgeRepository(decisions=(decision,))
    assert repository.approved_decisions("meridian", "daily grain", 5) == (decision,)
    assert repository.approved_decisions("other", "daily grain", 5) == ()
