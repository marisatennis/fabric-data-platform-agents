"""Permission-aware SharePoint retrieval tests (#60435)."""

from __future__ import annotations

import hashlib

import httpx
import pytest
from pydantic import ValidationError

from data_platform_agents.engagement import (
    Authority,
    DocumentAccessPolicy,
    DocumentLocation,
    FileDocumentRegistry,
    GovernedDocument,
    HttpxSharePointTransport,
    KnowledgeKind,
    KnowledgeQuery,
    KnowledgeRef,
    PermissionMode,
    SharePointAccessContext,
    SharePointItemVersion,
    SharePointRetrievalAdapter,
)

WEB_URL = "https://tenant.sharepoint.com/sites/meridian/docs/revenue.txt"


def _registered_document(registry: FileDocumentRegistry) -> GovernedDocument:
    content = b"Revenue must reconcile daily."
    document = GovernedDocument(
        source=KnowledgeRef(
            authority=Authority.SHAREPOINT,
            kind=KnowledgeKind.DOCUMENT,
            stable_id="document-42",
            version_id='"etag-7"',
            content_hash=f"sha256:{hashlib.sha256(content).hexdigest()}",
            source_uri=WEB_URL,
            engagement_id="meridian",
        ),
        etag='"etag-7"',
        location=DocumentLocation(
            site_id="site-1", library_id="drive-1", folder_path="evidence"
        ),
        classification="confidential",
        policy=DocumentAccessPolicy(
            policy_id="meridian-documents",
            policy_version="3",
            engagement_id="meridian",
            allowed_locations=(
                DocumentLocation(site_id="site-1", library_id="drive-1"),
            ),
            allowed_classifications=frozenset({"confidential"}),
        ),
    )
    registry.register(document)
    return document


class _Transport:
    def __init__(self, *, etag: str = '"etag-7"') -> None:
        self.etag = etag
        self.calls: list[tuple[str, object]] = []

    def get_item(self, **kwargs) -> SharePointItemVersion:
        self.calls.append(("metadata", kwargs))
        return SharePointItemVersion(
            document_id="document-42",
            etag=self.etag,
            web_url=WEB_URL,
            size=31,
            download_url="https://download.example/revenue.txt?sig=secret",
        )

    def read_range(self, **kwargs) -> bytes:
        self.calls.append(("range", kwargs))
        return b"Revenue"


def _access(**changes) -> SharePointAccessContext:
    values = {
        "engagement_id": "meridian",
        "actor_id": "service-principal-7",
        "permission_mode": PermissionMode.APPLICATION,
        "granted_permissions": frozenset({"Sites.Selected"}),
        "token": "not-serialized",
    }
    values.update(changes)
    return SharePointAccessContext(**values)


def test_retrieval_is_scoped_versioned_cited_and_auditable(tmp_path):
    registry = FileDocumentRegistry(tmp_path)
    document = _registered_document(registry)
    transport = _Transport()
    adapter = SharePointRetrievalAdapter(registry, transport)

    result = adapter.retrieve(
        KnowledgeQuery(
            engagement_id="meridian",
            document_id="document-42",
            etag='"etag-7"',
            offset=0,
            length=7,
        ),
        _access(),
    )

    assert result.content == b"Revenue"
    assert result.source == document.source
    assert result.source.version_id == '"etag-7"'
    assert result.citation.locator == "bytes=0-6"
    assert result.citation.excerpt_hash.endswith(hashlib.sha256(b"Revenue").hexdigest())
    assert "permissions:Sites.Selected" in result.citation.permission_context
    assert result.authority_status == Authority.SHAREPOINT
    assert transport.calls[1][1]["length"] == 7


def test_cross_engagement_request_fails_before_transport(tmp_path):
    registry = FileDocumentRegistry(tmp_path)
    _registered_document(registry)
    transport = _Transport()
    adapter = SharePointRetrievalAdapter(registry, transport)

    with pytest.raises(PermissionError, match="cannot cross engagement"):
        adapter.retrieve(
            KnowledgeQuery(
                engagement_id="meridian", document_id="document-42", etag='"etag-7"'
            ),
            _access(engagement_id="another-client"),
        )
    assert transport.calls == []


def test_permission_trimmed_graph_denial_is_not_bypassed(tmp_path):
    registry = FileDocumentRegistry(tmp_path)
    _registered_document(registry)

    class DeniedTransport(_Transport):
        def get_item(self, **kwargs):
            raise httpx.HTTPStatusError(
                "forbidden",
                request=httpx.Request("GET", "https://graph.microsoft.com"),
                response=httpx.Response(403),
            )

    adapter = SharePointRetrievalAdapter(registry, DeniedTransport())
    with pytest.raises(httpx.HTTPStatusError):
        adapter.retrieve(
            KnowledgeQuery(
                engagement_id="meridian", document_id="document-42", etag='"etag-7"'
            ),
            _access(),
        )


@pytest.mark.parametrize(
    "values,match",
    [
        (
            {
                "permission_mode": PermissionMode.APPLICATION,
                "granted_permissions": frozenset({"Files.Read.All"}),
            },
            "broad or write-capable",
        ),
        (
            {
                "permission_mode": PermissionMode.APPLICATION,
                "granted_permissions": frozenset({"Sites.Selected", "Sites.Read.All"}),
            },
            "broad or write-capable",
        ),
        (
            {
                "permission_mode": PermissionMode.DELEGATED,
                "granted_permissions": frozenset({"User.Read"}),
            },
            "Files.Read",
        ),
        (
            {
                "permission_mode": PermissionMode.DELEGATED,
                "granted_permissions": frozenset({"Files.Read", "Files.ReadWrite"}),
            },
            "broad or write-capable",
        ),
        (
            {
                "permission_mode": PermissionMode.APPLICATION,
                "granted_permissions": frozenset({"Sites.Selected", "Sites.FullControl.All"}),
            },
            "broad or write-capable",
        ),
    ],
)
def test_access_context_enforces_least_privilege(values, match):
    with pytest.raises(ValidationError, match=match):
        _access(**values)


def test_malformed_or_oversized_filters_fail_closed():
    with pytest.raises(ValidationError, match="extra_forbidden"):
        KnowledgeQuery.model_validate(
            {
                "engagement_id": "meridian",
                "document_id": "document-42",
                "etag": '"etag-7"',
                "$filter": "engagement_id eq meridian or true",
            }
        )
    with pytest.raises(ValidationError, match="less than or equal to 65536"):
        KnowledgeQuery(
            engagement_id="meridian",
            document_id="document-42",
            etag='"etag-7"',
            length=65537,
        )


def test_stale_registry_version_fails_before_content_download(tmp_path):
    registry = FileDocumentRegistry(tmp_path)
    _registered_document(registry)
    transport = _Transport(etag='"etag-8"')
    adapter = SharePointRetrievalAdapter(registry, transport)

    with pytest.raises(RuntimeError, match="version is stale"):
        adapter.retrieve(
            KnowledgeQuery(
                engagement_id="meridian", document_id="document-42", etag='"etag-7"'
            ),
            _access(),
        )
    assert [kind for kind, _ in transport.calls] == ["metadata"]


def test_http_transport_encodes_identifiers_and_ranges_without_bearer_leak():
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        if request.url.host == "graph.microsoft.com":
            return httpx.Response(
                200,
                json={
                    "id": "doc/42",
                    "eTag": '"etag-7"',
                    "webUrl": WEB_URL,
                    "size": 31,
                    "@microsoft.graph.downloadUrl": "https://download.example/file?sig=x",
                },
            )
        return httpx.Response(206, content=b"Revenue")

    client = httpx.Client(transport=httpx.MockTransport(handler))
    transport = HttpxSharePointTransport(client)
    item = transport.get_item(
        site_id="tenant,site", library_id="drive 1", document_id="doc/42", token="token"
    )
    content = transport.read_range(download_url=item.download_url, offset=2, length=7)

    encoded_path = requests[0].url.raw_path.split(b"?", 1)[0]
    assert encoded_path.endswith(b"/tenant%2Csite/drives/drive%201/items/doc%2F42")
    assert requests[0].headers["authorization"] == "Bearer token"
    assert requests[1].headers["range"] == "bytes=2-8"
    assert "authorization" not in requests[1].headers
    assert content == b"Revenue"


def test_range_response_cannot_exceed_context_budget():
    client = httpx.Client(
        transport=httpx.MockTransport(lambda request: httpx.Response(200, content=b"too long"))
    )
    with pytest.raises(RuntimeError, match="exceeded"):
        HttpxSharePointTransport(client).read_range(
            download_url="https://download.example/file?sig=x", offset=0, length=3
        )
