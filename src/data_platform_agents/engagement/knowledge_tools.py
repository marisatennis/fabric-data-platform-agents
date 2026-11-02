"""Scoped, read-only knowledge capabilities for framework nodes (#60437)."""

from __future__ import annotations

import hashlib
from datetime import UTC, datetime
from typing import Any, Protocol

from pydantic import BaseModel, ConfigDict, Field, model_validator

from .document_registry import DocumentRegistry, GovernedDocument
from .knowledge import Authority, CitationRef, KnowledgeRef
from .sharepoint import (
    KnowledgeQuery,
    KnowledgeResult,
    SharePointAccessContext,
    SharePointRetrievalAdapter,
)


class KnowledgeToolContext(BaseModel):
    """Framework-supplied caller scope, never inferred by a tool."""

    model_config = ConfigDict(extra="forbid", frozen=True)
    engagement_id: str = Field(min_length=1)
    actor_id: str = Field(min_length=1)
    principals: frozenset[str] = Field(min_length=1)


class KnowledgeToolAudit(BaseModel):
    """Content-free receipt for one read-only tool call."""

    model_config = ConfigDict(extra="forbid", frozen=True)
    tool_name: str
    engagement_id: str
    actor_id: str
    request_hash: str = Field(pattern=r"^sha256:[0-9a-f]{64}$")
    result_count: int = Field(ge=0)
    citation_count: int = Field(ge=0)
    read_only: bool = True
    recorded_at: datetime = Field(default_factory=lambda: datetime.now(UTC))


class KnowledgeAuditSink(Protocol):
    def record(self, receipt: KnowledgeToolAudit) -> None: ...


class DocumentSearchRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    query: str = Field(min_length=2, max_length=500)
    collection_id: str = Field(min_length=1, max_length=128)
    limit: int = Field(default=5, ge=1, le=20)


class DocumentSearchMatch(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    source: KnowledgeRef
    citation: CitationRef
    summary: str = Field(min_length=1, max_length=1000)


class DocumentSearchBackend(Protocol):
    def search(
        self, request: DocumentSearchRequest, context: KnowledgeToolContext
    ) -> tuple[DocumentSearchMatch, ...]: ...


class CitedExcerptRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    document_id: str = Field(min_length=1)
    etag: str = Field(min_length=1)
    offset: int = Field(default=0, ge=0)
    length: int = Field(default=8192, gt=0, le=64 * 1024)


class CitationResolutionRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    citation: CitationRef


class RepositoryQuery(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    query: str = Field(min_length=2, max_length=500)
    limit: int = Field(default=5, ge=1, le=20)


class ApprovedDecision(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    decision_id: str = Field(min_length=1)
    summary: str = Field(min_length=1, max_length=2000)
    artifact: KnowledgeRef
    citations: tuple[CitationRef, ...] = Field(min_length=1)

    @model_validator(mode="after")
    def authoritative_artifact(self) -> ApprovedDecision:
        if self.artifact.authority != Authority.ENGAGEMENT_ARTIFACT_STORE:
            raise ValueError("approved decision must come from the engagement artifact store")
        return self


class MappingPrecedent(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    precedent_id: str = Field(min_length=1)
    summary: str = Field(min_length=1, max_length=2000)
    mapping: KnowledgeRef
    citations: tuple[CitationRef, ...] = Field(min_length=1)

    @model_validator(mode="after")
    def authoritative_mapping(self) -> MappingPrecedent:
        if self.mapping.authority != Authority.ENGAGEMENT_ARTIFACT_STORE:
            raise ValueError("mapping precedent must come from the engagement artifact store")
        return self


class GovernedKnowledgeRepository(Protocol):
    def approved_decisions(
        self, engagement_id: str, query: str, limit: int
    ) -> tuple[ApprovedDecision, ...]: ...

    def mapping_precedents(
        self, engagement_id: str, query: str, limit: int
    ) -> tuple[MappingPrecedent, ...]: ...


class SnapshotKnowledgeRepository:
    """Deterministic repository over artifacts loaded by a framework context provider."""

    def __init__(self, decisions=(), precedents=()) -> None:
        self.decisions = tuple(decisions)
        self.precedents = tuple(precedents)

    def approved_decisions(self, engagement_id, query, limit):
        return self._search(self.decisions, engagement_id, query, limit, "artifact")

    def mapping_precedents(self, engagement_id, query, limit):
        return self._search(self.precedents, engagement_id, query, limit, "mapping")

    @staticmethod
    def _search(records, engagement_id, query, limit, reference_field):
        terms = query.casefold().split()
        matches = []
        for record in records:
            reference = getattr(record, reference_field)
            if reference.engagement_id != engagement_id:
                continue
            if all(term in record.summary.casefold() for term in terms):
                matches.append(record)
            if len(matches) == limit:
                break
        return tuple(matches)


class ScopedKnowledgeTools:
    """Five deterministic reads exposed to bounded Agent Framework nodes."""

    tool_names = frozenset(
        {
            "document_search",
            "cited_excerpt",
            "citation_resolution",
            "approved_decisions",
            "mapping_precedents",
        }
    )

    def __init__(
        self,
        *,
        search: DocumentSearchBackend,
        retrieval: SharePointRetrievalAdapter,
        registry: DocumentRegistry,
        repository: GovernedKnowledgeRepository,
        audit: KnowledgeAuditSink,
    ) -> None:
        self.search = search
        self.retrieval = retrieval
        self.registry = registry
        self.repository = repository
        self.audit = audit

    def document_search(
        self, request: DocumentSearchRequest, context: KnowledgeToolContext
    ) -> tuple[DocumentSearchMatch, ...]:
        results = self.search.search(request, context)
        self._bounded(results, request.limit)
        self._scope_citations(results, context.engagement_id)
        self._audit("document_search", request, context, len(results), len(results))
        return results

    def cited_excerpt(
        self,
        request: CitedExcerptRequest,
        context: KnowledgeToolContext,
        access: SharePointAccessContext,
    ) -> KnowledgeResult:
        self._same_scope(context.engagement_id, access.engagement_id)
        result = self.retrieval.retrieve(
            KnowledgeQuery(
                engagement_id=context.engagement_id,
                document_id=request.document_id,
                etag=request.etag,
                offset=request.offset,
                length=request.length,
            ),
            access,
        )
        self._audit("cited_excerpt", request, context, 1, 1)
        return result

    def resolve_citation(
        self, request: CitationResolutionRequest, context: KnowledgeToolContext
    ) -> GovernedDocument:
        source = request.citation.source
        self._same_scope(context.engagement_id, source.engagement_id)
        document = self.registry.get(
            context.engagement_id, source.stable_id, source.version_id
        )
        if document.source != source:
            raise RuntimeError("citation does not resolve to the registered source version")
        self._audit("citation_resolution", request, context, 1, 1)
        return document

    def approved_decisions(
        self, request: RepositoryQuery, context: KnowledgeToolContext
    ) -> tuple[ApprovedDecision, ...]:
        results = self.repository.approved_decisions(
            context.engagement_id, request.query, request.limit
        )
        self._validate_repository_results(results, request.limit, context.engagement_id)
        self._audit(
            "approved_decisions", request, context, len(results), self._citation_count(results)
        )
        return results

    def mapping_precedents(
        self, request: RepositoryQuery, context: KnowledgeToolContext
    ) -> tuple[MappingPrecedent, ...]:
        results = self.repository.mapping_precedents(
            context.engagement_id, request.query, request.limit
        )
        self._validate_repository_results(results, request.limit, context.engagement_id)
        self._audit(
            "mapping_precedents", request, context, len(results), self._citation_count(results)
        )
        return results

    def _audit(self, name, request, context, result_count, citation_count) -> None:
        digest = hashlib.sha256(request.model_dump_json().encode()).hexdigest()
        self.audit.record(
            KnowledgeToolAudit(
                tool_name=name,
                engagement_id=context.engagement_id,
                actor_id=context.actor_id,
                request_hash=f"sha256:{digest}",
                result_count=result_count,
                citation_count=citation_count,
            )
        )

    @staticmethod
    def _bounded(results: tuple[Any, ...], limit: int) -> None:
        if len(results) > limit:
            raise RuntimeError("knowledge backend exceeded the requested result bound")

    @staticmethod
    def _same_scope(expected: str, actual: str) -> None:
        if expected != actual:
            raise PermissionError("knowledge tool cannot cross engagement boundaries")

    @classmethod
    def _scope_citations(cls, results, engagement_id: str) -> None:
        for result in results:
            cls._same_scope(engagement_id, result.citation.source.engagement_id)

    @classmethod
    def _validate_repository_results(cls, results, limit, engagement_id) -> None:
        cls._bounded(results, limit)
        for result in results:
            if not result.citations:
                raise RuntimeError("governed repository result is not cited")
            for citation in result.citations:
                cls._same_scope(engagement_id, citation.source.engagement_id)
            record = getattr(result, "artifact", getattr(result, "mapping", None))
            cls._same_scope(engagement_id, record.engagement_id)

    @staticmethod
    def _citation_count(results) -> int:
        return sum(len(result.citations) for result in results)
