"""Optional Azure AI Search projection tests (#60436)."""

from __future__ import annotations

import hashlib
from datetime import UTC, datetime, timedelta

import httpx
import pytest
from pydantic import ValidationError

from data_platform_agents.engagement import (
    ApprovedSearchDocument,
    Authority,
    AzureSearchProjection,
    DocumentAccessPolicy,
    DocumentLocation,
    GovernedDocument,
    HttpxAzureSearchBatchClient,
    KnowledgeKind,
    KnowledgeRef,
    SearchCopyPolicy,
)

NOW = datetime(2026, 8, 31, 12, 0, tzinfo=UTC)


class _BatchClient:
    def __init__(self) -> None:
        self.batches: list[list[dict]] = []

    def index_documents(self, actions):
        self.batches.append(actions)


def _document(*, etag='"etag-7"', engagement_id="meridian"):
    text = "Revenue must reconcile daily."
    return GovernedDocument(
        source=KnowledgeRef(
            authority=Authority.SHAREPOINT,
            kind=KnowledgeKind.DOCUMENT,
            stable_id="document-42",
            version_id=etag,
            content_hash=f"sha256:{hashlib.sha256(text.encode()).hexdigest()}",
            source_uri="https://tenant.sharepoint.com/sites/meridian/docs/revenue.txt",
            engagement_id=engagement_id,
            observed_at=NOW,
        ),
        etag=etag,
        location=DocumentLocation(site_id="site-1", library_id="drive-1"),
        classification="confidential",
        policy=DocumentAccessPolicy(
            policy_id="documents",
            policy_version="1",
            engagement_id=engagement_id,
            allowed_locations=(DocumentLocation(site_id="site-1", library_id="drive-1"),),
            allowed_classifications=frozenset({"confidential"}),
        ),
    )


def _approved(**changes):
    values = {
        "collection_id": "requirements",
        "document": _document(),
        "text": "Revenue must reconcile daily.",
        "acl_principals": frozenset({"group-finance", "user-owner"}),
        "source_observed_at": NOW - timedelta(minutes=10),
    }
    values.update(changes)
    return ApprovedSearchDocument(**values)


def _policy(**changes):
    values = {
        "policy_id": "search-copy",
        "policy_version": "2",
        "engagement_id": "meridian",
        "enabled": True,
        "approved_collections": frozenset({"requirements"}),
        "maximum_source_age": timedelta(hours=1),
    }
    values.update(changes)
    return SearchCopyPolicy(**values)


def test_copy_requires_enabled_approved_collection():
    client = _BatchClient()
    with pytest.raises(PermissionError, match="disabled"):
        AzureSearchProjection(client, _policy(enabled=False), now=lambda: NOW).sync(
            "requirements", [_approved()]
        )
    with pytest.raises(PermissionError, match="not approved"):
        AzureSearchProjection(client, _policy(), now=lambda: NOW).sync("other", [])
    assert client.batches == []


def test_copy_retains_acl_freshness_policy_and_non_authoritative_lineage():
    client = _BatchClient()
    snapshot = AzureSearchProjection(client, _policy(), now=lambda: NOW).sync(
        "requirements", [_approved()]
    )
    copied = snapshot.documents[0]
    assert copied.acl_principals == ("group-finance", "user-owner")
    assert copied.source_identity == 'sharepoint:document-42@"etag-7"'
    assert copied.copy_policy_id == "search-copy"
    assert copied.copied_at == NOW
    assert copied.authority == Authority.DERIVED_PROJECTION
    knowledge_projection = copied.as_knowledge_projection()
    assert knowledge_projection.rebuildable
    assert knowledge_projection.projection.content_hash != copied.source_hash
    assert knowledge_projection.source_hashes == [copied.source_hash]
    assert client.batches[0][0]["@search.action"] == "mergeOrUpload"


def test_stale_source_is_rejected_before_index_write():
    client = _BatchClient()
    with pytest.raises(RuntimeError, match="too stale"):
        AzureSearchProjection(client, _policy(), now=lambda: NOW).sync(
            "requirements", [_approved(source_observed_at=NOW - timedelta(hours=2))]
        )
    assert client.batches == []


def test_future_source_observation_is_rejected():
    client = _BatchClient()
    with pytest.raises(RuntimeError, match="in the future"):
        AzureSearchProjection(client, _policy(), now=lambda: NOW).sync(
            "requirements", [_approved(source_observed_at=NOW + timedelta(minutes=1))]
        )
    assert client.batches == []


def test_version_acl_and_text_update_the_same_stable_key():
    client = _BatchClient()
    projection = AzureSearchProjection(client, _policy(), now=lambda: NOW)
    first = projection.sync("requirements", [_approved()])
    updated = projection.sync(
        "requirements",
        [
            _approved(
                document=_document(etag='"etag-8"'),
                text="Revenue reconciles every hour.",
                acl_principals=frozenset({"group-finance"}),
            )
        ],
        previous=first,
    )
    assert updated.documents[0].key == first.documents[0].key
    assert client.batches[1][0]["source_version"] == '"etag-8"'
    assert client.batches[1][0]["acl_principals"] == ["group-finance"]


def test_unchanged_sync_is_idempotent_and_retains_copy_timestamp():
    client = _BatchClient()
    projection = AzureSearchProjection(client, _policy(), now=lambda: NOW)
    first = projection.sync("requirements", [_approved()])
    second = projection.sync("requirements", [_approved()], previous=first)

    assert second == first
    assert client.batches == [client.batches[0], []]


def test_deletion_is_synchronized_and_projection_rebuilds():
    client = _BatchClient()
    projection = AzureSearchProjection(client, _policy(), now=lambda: NOW)
    existing = projection.sync("requirements", [_approved()])
    empty = projection.sync("requirements", [], previous=existing)
    assert client.batches[1] == [
        {"@search.action": "delete", "key": existing.documents[0].key}
    ]
    rebuilt = projection.sync("requirements", [_approved()], previous=empty)
    assert rebuilt.documents[0].source_identity == existing.documents[0].source_identity


def test_acl_and_engagement_scope_fail_closed():
    with pytest.raises(ValidationError):
        _approved(acl_principals=frozenset())
    client = _BatchClient()
    with pytest.raises(PermissionError, match="another engagement"):
        AzureSearchProjection(client, _policy(), now=lambda: NOW).sync(
            "requirements", [_approved(document=_document(engagement_id="other"))]
        )
    assert client.batches == []


def test_http_client_uses_rbac_bearer_and_stable_api():
    requests: list[httpx.Request] = []

    def handler(request):
        requests.append(request)
        return httpx.Response(200, json={"value": [{"key": "abc", "status": True}]})

    client = HttpxAzureSearchBatchClient(
        endpoint="https://example.search.windows.net",
        index_name="engagement docs",
        token="token",
        client=httpx.Client(transport=httpx.MockTransport(handler)),
    )
    client.index_documents([{"@search.action": "delete", "key": "abc"}])
    request = requests[0]
    assert request.url.raw_path.split(b"?", 1)[0].endswith(
        b"/indexes/engagement%20docs/docs/index"
    )
    assert request.url.params["api-version"] == "2026-04-01"
    assert request.headers["authorization"] == "Bearer token"


def test_partial_index_failure_is_not_success():
    client = HttpxAzureSearchBatchClient(
        endpoint="https://example.search.windows.net",
        index_name="docs",
        token="token",
        client=httpx.Client(
            transport=httpx.MockTransport(
                lambda request: httpx.Response(
                    200, json={"value": [{"key": "failed-key", "status": False}]}
                )
            )
        ),
    )
    with pytest.raises(RuntimeError, match="failed-key"):
        client.index_documents([{"@search.action": "delete", "key": "failed-key"}])
