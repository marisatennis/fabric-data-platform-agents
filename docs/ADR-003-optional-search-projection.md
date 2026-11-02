# ADR-003: Optional copying to a rebuildable search projection

**Status:** Accepted · **Date:** 2026-08-31 · **ADO:** #60436

## Decision

Azure AI Search is disabled by default. An engagement may enable it only through
a versioned `SearchCopyPolicy` naming the approved collections and maximum
source-metadata age. The evaluation or operational requirement justifying the
copy must be recorded with that policy outside this repository.

The index is a disposable performance projection. SharePoint remains the
authority for human documents. Every indexed record retains engagement and
collection scope, authoritative document identity, URI, ETag/version, content
hash, copy-policy version, copy time, and the source ACL principals used for
security trimming. Only bounded approved text is copied; bearer tokens and
document-registry policy objects are not indexed.

Copying fails closed when disabled, a collection is not approved, source
metadata is stale, ACL principals are missing, or engagement scope differs.
Updates use a stable document key and `mergeOrUpload`. A sync deletes records
no longer present in the approved collection. The index can be deleted and
rebuilt from the authoritative registry and approved SharePoint retrieval
results; no workflow decision may rely on it as the sole source of truth.

## Consequences

- Search availability never changes document authority or workflow state.
- ACL changes require fresh approved input and update the projection record.
- Source deletion produces an explicit index delete during synchronization.
- Freshness remains visible through source version, hash, and copy timestamp.
- Live Azure validation is required before claiming a deployed index enforces
  permission trimming.
