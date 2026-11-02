"""Authoritative knowledge and provenance contracts (#60433).

These models identify facts across system boundaries.  They do not fetch,
index, or mutate any source system; those responsibilities belong to adapters
and graph activities.
"""

from __future__ import annotations

import hashlib
from datetime import UTC, datetime
from enum import StrEnum

from pydantic import BaseModel, ConfigDict, Field, model_validator


class Authority(StrEnum):
    """Systems that own business truth, plus explicitly non-authoritative views."""

    SHAREPOINT = "sharepoint"
    GIT = "git"
    FABRIC = "fabric"
    AZURE_DEVOPS = "azure-devops"
    WORKFLOW_STORE = "workflow-store"
    ENGAGEMENT_ARTIFACT_STORE = "engagement-artifact-store"
    DERIVED_PROJECTION = "derived-projection"


class KnowledgeKind(StrEnum):
    DOCUMENT = "document"
    CODE = "code"
    ARTIFACT = "artifact"
    EXECUTION = "execution"
    WORK_ITEM = "work-item"
    PULL_REQUEST = "pull-request"
    WORKFLOW_STATE = "workflow-state"
    SEARCH_RECORD = "search-record"
    RELATIONSHIP_RECORD = "relationship-record"


_AUTHORITIES_BY_KIND: dict[KnowledgeKind, frozenset[Authority]] = {
    KnowledgeKind.DOCUMENT: frozenset({Authority.SHAREPOINT}),
    KnowledgeKind.CODE: frozenset({Authority.GIT}),
    KnowledgeKind.ARTIFACT: frozenset({Authority.ENGAGEMENT_ARTIFACT_STORE}),
    KnowledgeKind.EXECUTION: frozenset({Authority.FABRIC}),
    KnowledgeKind.WORK_ITEM: frozenset({Authority.AZURE_DEVOPS}),
    KnowledgeKind.PULL_REQUEST: frozenset({Authority.AZURE_DEVOPS}),
    KnowledgeKind.WORKFLOW_STATE: frozenset({Authority.WORKFLOW_STORE}),
    KnowledgeKind.SEARCH_RECORD: frozenset({Authority.DERIVED_PROJECTION}),
    KnowledgeKind.RELATIONSHIP_RECORD: frozenset({Authority.DERIVED_PROJECTION}),
}


class KnowledgeRef(BaseModel):
    """Stable identity for one version of a record in its owning system."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    authority: Authority
    kind: KnowledgeKind
    stable_id: str = Field(min_length=1)
    version_id: str = Field(min_length=1)
    content_hash: str = Field(pattern=r"^sha256:[0-9a-f]{64}$")
    source_uri: str = Field(min_length=1)
    engagement_id: str
    observed_at: datetime = Field(default_factory=lambda: datetime.now(UTC))

    @model_validator(mode="after")
    def authority_owns_kind(self) -> KnowledgeRef:
        if self.authority not in _AUTHORITIES_BY_KIND[self.kind]:
            raise ValueError(
                f"{self.authority.value} is not authoritative for {self.kind.value}"
            )
        return self

    @property
    def identity(self) -> str:
        return f"{self.authority.value}:{self.stable_id}@{self.version_id}"


class CitationRef(BaseModel):
    """Bounded, verifiable location inside an authoritative record version."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    source: KnowledgeRef
    locator: str = Field(min_length=1)
    excerpt_hash: str = Field(pattern=r"^sha256:[0-9a-f]{64}$")
    retrieved_at: datetime = Field(default_factory=lambda: datetime.now(UTC))
    permission_context: str = Field(min_length=1)

    @classmethod
    def from_excerpt(
        cls,
        *,
        source: KnowledgeRef,
        locator: str,
        excerpt: str,
        permission_context: str,
    ) -> CitationRef:
        return cls(
            source=source,
            locator=locator,
            excerpt_hash=f"sha256:{hashlib.sha256(excerpt.encode()).hexdigest()}",
            permission_context=permission_context,
        )


class ProvenanceLink(BaseModel):
    """Hash-bound derivation edge from evidence to a produced record."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    relation: str = Field(min_length=1)
    sources: list[KnowledgeRef] = Field(min_length=1)
    target: KnowledgeRef
    producer_node: str = Field(min_length=1)
    created_at: datetime = Field(default_factory=lambda: datetime.now(UTC))

    @model_validator(mode="after")
    def same_engagement(self) -> ProvenanceLink:
        engagements = {self.target.engagement_id, *(s.engagement_id for s in self.sources)}
        if len(engagements) != 1:
            raise ValueError("provenance cannot cross engagement boundaries")
        return self


class DerivedProjection(BaseModel):
    """Rebuildable search or relationship view over authoritative versions."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    projection: KnowledgeRef
    source_identities: list[str] = Field(min_length=1)
    source_hashes: list[str] = Field(min_length=1)
    rebuildable: bool = True

    @model_validator(mode="after")
    def enforce_projection_semantics(self) -> DerivedProjection:
        if self.projection.authority != Authority.DERIVED_PROJECTION:
            raise ValueError("projection must be marked derived-projection")
        if not self.rebuildable:
            raise ValueError("derived projections must be rebuildable")
        if len(self.source_identities) != len(self.source_hashes):
            raise ValueError("every projected source requires an identity and hash")
        return self

