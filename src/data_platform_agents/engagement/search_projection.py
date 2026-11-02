"""Optional, rebuildable Azure AI Search projection (#60436)."""

from __future__ import annotations

import hashlib
from datetime import UTC, datetime, timedelta
from enum import StrEnum
from typing import Any, Protocol
from urllib.parse import quote, urlparse

import httpx
from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, model_validator

from .document_registry import GovernedDocument
from .knowledge import Authority, DerivedProjection, KnowledgeKind, KnowledgeRef


class SearchIndexAction(StrEnum):
    MERGE_OR_UPLOAD = "mergeOrUpload"
    DELETE = "delete"


class SearchCopyPolicy(BaseModel):
    """Explicit decision authorizing a bounded copy into one search index."""

    model_config = ConfigDict(extra="forbid", frozen=True)
    policy_id: str = Field(min_length=1)
    policy_version: str = Field(min_length=1)
    engagement_id: str = Field(min_length=1)
    enabled: bool = False
    approved_collections: frozenset[str] = Field(default_factory=frozenset)
    maximum_source_age: timedelta = Field(default=timedelta(hours=24), gt=timedelta(0))

    @model_validator(mode="after")
    def enabled_policy_has_collection(self) -> SearchCopyPolicy:
        if self.enabled and not self.approved_collections:
            raise ValueError("enabled search copying requires an approved collection")
        return self


class ApprovedSearchDocument(BaseModel):
    """Permission metadata and bounded text approved for projection."""

    model_config = ConfigDict(extra="forbid", frozen=True)
    collection_id: str = Field(min_length=1)
    document: GovernedDocument
    text: str = Field(min_length=1)
    acl_principals: frozenset[str] = Field(min_length=1)
    source_observed_at: AwareDatetime


class SearchProjectionDocument(BaseModel):
    """One non-authoritative search record tied to an authoritative version."""

    model_config = ConfigDict(extra="forbid", frozen=True)
    key: str = Field(pattern=r"^[0-9a-f]{64}$")
    engagement_id: str
    collection_id: str
    source_identity: str
    source_hash: str
    source_version: str
    source_uri: str
    text: str
    acl_principals: tuple[str, ...] = Field(min_length=1)
    copied_at: AwareDatetime
    copy_policy_id: str
    copy_policy_version: str
    authority: Authority = Authority.DERIVED_PROJECTION
    rebuildable: bool = True

    @model_validator(mode="after")
    def projection_is_never_authoritative(self) -> SearchProjectionDocument:
        if self.authority != Authority.DERIVED_PROJECTION or not self.rebuildable:
            raise ValueError("search records must be rebuildable derived projections")
        return self

    def as_knowledge_projection(self) -> DerivedProjection:
        projection_hash = hashlib.sha256(self.model_dump_json().encode()).hexdigest()
        projection = KnowledgeRef(
            authority=Authority.DERIVED_PROJECTION,
            kind=KnowledgeKind.SEARCH_RECORD,
            stable_id=self.key,
            version_id=self.source_version,
            content_hash=f"sha256:{projection_hash}",
            source_uri=f"urn:azure-ai-search:{self.collection_id}:{self.key}",
            engagement_id=self.engagement_id,
            observed_at=self.copied_at,
        )
        return DerivedProjection(
            projection=projection,
            source_identities=[self.source_identity],
            source_hashes=[self.source_hash],
        )


class SearchProjectionSnapshot(BaseModel):
    """Replaceable local knowledge of the records copied to the index."""

    model_config = ConfigDict(extra="forbid", frozen=True)
    engagement_id: str
    collection_id: str
    documents: tuple[SearchProjectionDocument, ...] = ()

    @model_validator(mode="after")
    def validate_scope(self) -> SearchProjectionSnapshot:
        keys: set[str] = set()
        for document in self.documents:
            if (
                document.engagement_id != self.engagement_id
                or document.collection_id != self.collection_id
            ):
                raise ValueError("projection snapshot cannot mix engagement collections")
            if document.key in keys:
                raise ValueError(f"duplicate search projection key: {document.key}")
            keys.add(document.key)
        return self


class SearchIndexBatchClient(Protocol):
    """Narrow write-only mechanism for search projection maintenance."""

    def index_documents(self, actions: list[dict[str, Any]]) -> None: ...


class HttpxAzureSearchBatchClient:
    """Azure AI Search stable REST adapter using Entra bearer authentication."""

    def __init__(
        self,
        *,
        endpoint: str,
        index_name: str,
        token: str,
        client: httpx.Client | None = None,
        api_version: str = "2026-04-01",
    ) -> None:
        parsed = urlparse(endpoint)
        if parsed.scheme != "https" or not parsed.hostname:
            raise ValueError("Azure AI Search endpoint must be an HTTPS service URL")
        self.endpoint = endpoint.rstrip("/")
        self.index_name = index_name
        self.token = token
        self.client = client or httpx.Client(timeout=30)
        self.api_version = api_version

    def index_documents(self, actions: list[dict[str, Any]]) -> None:
        if not actions:
            return
        response = self.client.post(
            f"{self.endpoint}/indexes/{quote(self.index_name, safe='')}/docs/index",
            params={"api-version": self.api_version},
            headers={"Authorization": f"Bearer {self.token}"},
            json={"value": actions},
        )
        response.raise_for_status()
        failures = [item for item in response.json().get("value", []) if not item["status"]]
        if failures:
            keys = ", ".join(str(item.get("key", "unknown")) for item in failures)
            raise RuntimeError(f"Azure AI Search rejected projection actions for: {keys}")


class AzureSearchProjection:
    """Deterministic synchronizer for one approved engagement collection."""

    def __init__(
        self,
        client: SearchIndexBatchClient,
        policy: SearchCopyPolicy,
        *,
        now: Any | None = None,
    ) -> None:
        self.client = client
        self.policy = policy
        self._now = now or (lambda: datetime.now(UTC))

    def sync(
        self,
        collection_id: str,
        approved: list[ApprovedSearchDocument],
        previous: SearchProjectionSnapshot | None = None,
    ) -> SearchProjectionSnapshot:
        self._authorize_collection(collection_id)
        previous = previous or SearchProjectionSnapshot(
            engagement_id=self.policy.engagement_id, collection_id=collection_id
        )
        if (
            previous.engagement_id != self.policy.engagement_id
            or previous.collection_id != collection_id
        ):
            raise PermissionError("previous search snapshot belongs to another scope")

        copied_at = self._now()
        desired = [self._project(item, collection_id, copied_at) for item in approved]
        desired_by_key = {document.key: document for document in desired}
        if len(desired_by_key) != len(desired):
            raise ValueError("approved collection contains duplicate documents")
        previous_by_key = {document.key: document for document in previous.documents}

        actions: list[dict[str, Any]] = []
        for key in sorted(desired_by_key):
            document = desired_by_key[key]
            previous_document = previous_by_key.get(key)
            if previous_document is not None and self._equivalent(
                previous_document, document
            ):
                desired_by_key[key] = previous_document
            else:
                actions.append(self._upsert_action(document))
        for deleted_key in sorted(previous_by_key.keys() - desired_by_key.keys()):
            actions.append({"@search.action": SearchIndexAction.DELETE.value, "key": deleted_key})
        self.client.index_documents(actions)
        return SearchProjectionSnapshot(
            engagement_id=self.policy.engagement_id,
            collection_id=collection_id,
            documents=tuple(desired_by_key[key] for key in sorted(desired_by_key)),
        )

    def _authorize_collection(self, collection_id: str) -> None:
        if not self.policy.enabled:
            raise PermissionError("Azure AI Search copying is disabled by policy")
        if collection_id not in self.policy.approved_collections:
            raise PermissionError("collection is not approved for Azure AI Search copying")

    def _project(
        self, item: ApprovedSearchDocument, collection_id: str, copied_at: datetime
    ) -> SearchProjectionDocument:
        if item.collection_id != collection_id:
            raise PermissionError("approved document belongs to another collection")
        source = item.document.source
        if source.engagement_id != self.policy.engagement_id:
            raise PermissionError("approved document belongs to another engagement")
        source_age = copied_at - item.source_observed_at
        if source_age < timedelta(0):
            raise RuntimeError("approved source observation cannot be in the future")
        if source_age > self.policy.maximum_source_age:
            raise RuntimeError("approved source metadata is too stale to copy")
        key_material = f"{source.engagement_id}\0{collection_id}\0{source.stable_id}"
        return SearchProjectionDocument(
            key=hashlib.sha256(key_material.encode()).hexdigest(),
            engagement_id=source.engagement_id,
            collection_id=collection_id,
            source_identity=source.identity,
            source_hash=source.content_hash,
            source_version=source.version_id,
            source_uri=source.source_uri,
            text=item.text,
            acl_principals=tuple(sorted(item.acl_principals)),
            copied_at=copied_at,
            copy_policy_id=self.policy.policy_id,
            copy_policy_version=self.policy.policy_version,
        )

    @staticmethod
    def _upsert_action(document: SearchProjectionDocument) -> dict[str, Any]:
        payload = document.model_dump(mode="json")
        payload["@search.action"] = SearchIndexAction.MERGE_OR_UPLOAD.value
        return payload

    @staticmethod
    def _equivalent(
        previous: SearchProjectionDocument, desired: SearchProjectionDocument
    ) -> bool:
        return previous.model_dump(exclude={"copied_at"}) == desired.model_dump(
            exclude={"copied_at"}
        )
