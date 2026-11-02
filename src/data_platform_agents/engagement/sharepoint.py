"""Permission-aware, engagement-scoped SharePoint retrieval (#60435)."""

from __future__ import annotations

import hashlib
from datetime import UTC, datetime
from enum import StrEnum
from typing import Any, Protocol
from urllib.parse import quote, urlparse

import httpx
from pydantic import BaseModel, ConfigDict, Field, model_validator

from .document_registry import DocumentRegistry, GovernedDocument
from .knowledge import Authority, CitationRef, KnowledgeRef

_GRAPH_ROOT = "https://graph.microsoft.com/v1.0"
_MAX_EXCERPT_BYTES = 64 * 1024
_APPLICATION_SELECTED_PERMISSIONS = frozenset(
    {
        "Sites.Selected",
        "Lists.SelectedOperations.Selected",
        "ListItems.SelectedOperations.Selected",
        "Files.SelectedOperations.Selected",
    }
)
_BROAD_OR_WRITE_PERMISSIONS = frozenset(
    {
        "Files.Read.All",
        "Files.ReadWrite",
        "Files.ReadWrite.All",
        "Sites.FullControl.All",
        "Sites.Manage.All",
        "Sites.Read.All",
        "Sites.ReadWrite.All",
    }
)


class PermissionMode(StrEnum):
    DELEGATED = "delegated"
    APPLICATION = "application"


class SharePointAccessContext(BaseModel):
    """Auditable identity and effective Graph permissions for one retrieval."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    engagement_id: str = Field(min_length=1)
    actor_id: str = Field(min_length=1)
    permission_mode: PermissionMode
    granted_permissions: frozenset[str] = Field(min_length=1)
    token: str = Field(min_length=1, exclude=True, repr=False)

    @model_validator(mode="after")
    def enforce_least_privilege(self) -> SharePointAccessContext:
        broad = self.granted_permissions & _BROAD_OR_WRITE_PERMISSIONS
        if broad:
            raise ValueError(
                "retrieval rejects broad or write-capable Graph permissions: "
                + ", ".join(sorted(broad))
            )
        if self.permission_mode == PermissionMode.DELEGATED:
            if "Files.Read" not in self.granted_permissions:
                raise ValueError("delegated retrieval requires the least-privileged Files.Read")
        else:
            if not self.granted_permissions & _APPLICATION_SELECTED_PERMISSIONS:
                raise ValueError("application retrieval requires a selected-resource permission")
        return self

    @property
    def audit_label(self) -> str:
        permissions = ",".join(sorted(self.granted_permissions))
        return (
            f"engagement:{self.engagement_id};actor:{self.actor_id};"
            f"mode:{self.permission_mode.value};permissions:{permissions}"
        )


class KnowledgeQuery(BaseModel):
    """Narrow retrieval request; arbitrary OData filters are deliberately absent."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    engagement_id: str = Field(min_length=1)
    document_id: str = Field(min_length=1)
    etag: str = Field(min_length=1)
    offset: int = Field(default=0, ge=0)
    length: int = Field(default=8192, gt=0, le=_MAX_EXCERPT_BYTES)


class SharePointItemVersion(BaseModel):
    """Permission-trimmed metadata returned by Microsoft Graph."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    document_id: str = Field(min_length=1)
    etag: str = Field(min_length=1)
    web_url: str = Field(min_length=1)
    size: int = Field(ge=0)
    download_url: str = Field(min_length=1)


class KnowledgeResult(BaseModel):
    """Versioned, cited bytes retrieved under one recorded permission context."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    source: KnowledgeRef
    citation: CitationRef
    content: bytes
    offset: int = Field(ge=0)
    total_size: int = Field(ge=0)
    authority_status: Authority = Authority.SHAREPOINT
    retrieved_at: datetime = Field(default_factory=lambda: datetime.now(UTC))

    @model_validator(mode="after")
    def enforce_source_version(self) -> KnowledgeResult:
        if self.source != self.citation.source:
            raise ValueError("result and citation must reference the same document version")
        if self.authority_status != Authority.SHAREPOINT:
            raise ValueError("SharePoint results must retain SharePoint authority status")
        return self


class SharePointTransport(Protocol):
    """Narrow read-only Graph mechanism; it has no search or write operation."""

    def get_item(
        self, *, site_id: str, library_id: str, document_id: str, token: str
    ) -> SharePointItemVersion: ...

    def read_range(
        self, *, download_url: str, offset: int, length: int
    ) -> bytes: ...


class HttpxSharePointTransport:
    """Microsoft Graph v1.0 transport using an injected HTTP client."""

    def __init__(self, client: httpx.Client | None = None) -> None:
        self.client = client or httpx.Client(timeout=30, follow_redirects=True)

    def get_item(
        self, *, site_id: str, library_id: str, document_id: str, token: str
    ) -> SharePointItemVersion:
        components = (site_id, library_id, document_id)
        encoded = tuple(quote(component, safe="") for component in components)
        url = f"{_GRAPH_ROOT}/sites/{encoded[0]}/drives/{encoded[1]}/items/{encoded[2]}"
        response = self.client.get(
            url,
            params={"$select": "id,eTag,webUrl,size,@microsoft.graph.downloadUrl"},
            headers={"Authorization": f"Bearer {token}"},
        )
        response.raise_for_status()
        payload: dict[str, Any] = response.json()
        return SharePointItemVersion(
            document_id=payload["id"],
            etag=payload["eTag"],
            web_url=payload["webUrl"],
            size=payload["size"],
            download_url=payload["@microsoft.graph.downloadUrl"],
        )

    def read_range(self, *, download_url: str, offset: int, length: int) -> bytes:
        parsed = urlparse(download_url)
        if parsed.scheme != "https" or not parsed.hostname:
            raise ValueError("Graph returned an invalid preauthenticated download URL")
        end = offset + length - 1
        response = self.client.get(download_url, headers={"Range": f"bytes={offset}-{end}"})
        response.raise_for_status()
        if len(response.content) > length:
            raise RuntimeError("SharePoint range response exceeded the requested context budget")
        return response.content


class SharePointRetrievalAdapter:
    """Fail-closed capability joining registry policy with Graph enforcement."""

    def __init__(self, registry: DocumentRegistry, transport: SharePointTransport) -> None:
        self.registry = registry
        self.transport = transport

    def retrieve(
        self, query: KnowledgeQuery, access: SharePointAccessContext
    ) -> KnowledgeResult:
        if query.engagement_id != access.engagement_id:
            raise PermissionError("retrieval context cannot cross engagement boundaries")
        document = self.registry.get(query.engagement_id, query.document_id, query.etag)
        self._enforce_document_scope(document, access)
        item = self.transport.get_item(
            site_id=document.location.site_id,
            library_id=document.location.library_id,
            document_id=document.source.stable_id,
            token=access.token,
        )
        self._verify_authoritative_version(document, item)
        content = self.transport.read_range(
            download_url=item.download_url,
            offset=query.offset,
            length=query.length,
        )
        locator = (
            f"bytes={query.offset}-{query.offset + len(content) - 1}"
            if content
            else f"bytes={query.offset}-empty"
        )
        citation = CitationRef(
            source=document.source,
            locator=locator,
            excerpt_hash=f"sha256:{hashlib.sha256(content).hexdigest()}",
            permission_context=access.audit_label,
        )
        return KnowledgeResult(
            source=document.source,
            citation=citation,
            content=content,
            offset=query.offset,
            total_size=item.size,
            retrieved_at=citation.retrieved_at,
        )

    @staticmethod
    def _enforce_document_scope(
        document: GovernedDocument, access: SharePointAccessContext
    ) -> None:
        if document.source.engagement_id != access.engagement_id:
            raise PermissionError("registered document belongs to another engagement")

    @staticmethod
    def _verify_authoritative_version(
        document: GovernedDocument, item: SharePointItemVersion
    ) -> None:
        if item.document_id != document.source.stable_id:
            raise RuntimeError("SharePoint returned a different document identity")
        if item.etag != document.etag:
            raise RuntimeError("registered SharePoint document version is stale")
        if item.web_url != document.source.source_uri:
            raise RuntimeError("SharePoint source URI no longer matches the registry")
