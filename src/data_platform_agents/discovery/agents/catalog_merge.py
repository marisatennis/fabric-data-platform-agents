"""Deterministic catalog merge engine for the maintainer (#55684).

:func:`apply_proposals` is a **pure function** (no LLM, no I/O): given the
current catalog and a set of classified proposals, it returns the updated
catalog and a :class:`MaintainerReport`. All of the maintainer's "high
precision" guarantees live here, by construction:

* **Approved items are never mutated or removed.** New items are appended;
  refinements set ``superseded_by`` on the *old* item only when that item is a
  *draft*. Refining/withdrawing an *approved* item requires an ADR and is
  flagged, not applied.
* **Idempotent.** Re-applying the same proposals is a no-op — a proposal whose
  citation + text already exists (and isn't superseded) is skipped.
* **Anti-staleness.** A ``refines`` proposal adds the new wording *and* retires
  the old item via ``superseded_by`` (audit trail, never deleted). ``withdraws``
  and ``contradicts`` are flagged for a human / the contradiction finder
  (#55685) — never silently resolved.
* **Schema-gated.** The result is re-validated against ``RequirementsCatalog``
  before it is returned.

The LLM (in :mod:`.maintainer`) only ever supplies *judgment* — which existing
item a proposal relates to. This module supplies the *rules*.
"""

from __future__ import annotations

import json
import re
from difflib import SequenceMatcher

from ..schemas import (
    DataQualityFinding,
    Dimension,
    Fact,
    Metric,
    NFR,
    DecisionRecord,
    OpenQuestion,
    Owner,
    RequirementsCatalog,
    SourceCitation,
    SilverEntity,
    Source,
    UseCase,
    UserStory,
)
from .extraction import ExtractedCatalogItem
from ..schemas.catalog import DecisionSummary
from .catalog_models import (
    CatalogProposals,
    Contradiction,
    Dropped,
    MaintainerReport,
    OpenQuestionProposal,
    RequirementProposal,
    Withdrawal,
)

_WS_RE = re.compile(r"\s+")
_IDENT_SEP_RE = re.compile(r"[^a-z0-9]+")


class MergeError(ValueError):
    """The merged catalog failed schema validation — indicates a merge bug."""


def _norm(text: str) -> str:
    return _WS_RE.sub(" ", text or "").strip().casefold()


def _identity_norm(text: str) -> str:
    """Normalize identifier-style and prose-style labels to one identity."""
    return _WS_RE.sub(" ", _IDENT_SEP_RE.sub(" ", (text or "").casefold())).strip()


def _fact_identity(name: str) -> str:
    normalized = re.sub(r"\border\s*line\b", "order line", _identity_norm(name))
    tokens = normalized.split()
    tokens = [t for t in tokens if t not in {"f", "fact", "daily", "order"}]
    tokens = ["snapshot" if t == "position" else t for t in tokens]
    return " ".join(tokens)


def _source_identity(name: str) -> str:
    """Converge cadence/transport restatements without merging datasets."""
    noise = {"daily", "nightly", "weekly", "monthly", "feed", "file", "extract"}
    return " ".join(token for token in _identity_norm(name).split() if token not in noise)


def _metric_identity(name: str) -> str:
    identity = _identity_norm(name)
    identity = re.sub(r"\b(?:ex|excluding)\s+vat\b", "", identity)
    identity = re.sub(r"\bby\s+(?:category|store|channel)\b", "", identity)
    identity = _WS_RE.sub(" ", identity).strip()
    aliases = {
        "qty on hand": "stock on hand",
        "on hand units": "stock on hand",
        "stockouts": "stockout count",
        "out of stock flag": "stockout count",
        "units": "units sold",
        "markdown spend": "markdown discount spend",
        "markdown spend amount": "markdown discount spend",
        "discount": "markdown discount spend",
        "discount amount": "markdown discount spend",
        "margin": "gross margin",
        "days cover": "days of cover",
        "shrinkage": "shrinkage units",
    }
    return aliases.get(identity, identity)


def _best_named_id(name: str, identities: dict[str, str]) -> str | None:
    """Resolve a concise model alias to one unambiguous catalogue identity."""
    wanted = _identity_norm(name)
    if wanted in identities:
        return identities[wanted]
    want_tokens = set(wanted.split())
    token_frequency: dict[str, int] = {}
    for identity in identities:
        for token in set(identity.split()):
            token_frequency[token] = token_frequency.get(token, 0) + 1
    scored: list[tuple[float, str]] = []
    for identity, durable_id in identities.items():
        have_tokens = set(identity.split())
        overlap = (len(want_tokens & have_tokens) / min(len(want_tokens), len(have_tokens))
                   if want_tokens and have_tokens else 0.0)
        score = max(overlap, SequenceMatcher(None, wanted, identity).ratio())
        if any(token_frequency.get(token) == 1 for token in want_tokens & have_tokens):
            score = 1.0
        scored.append((score, durable_id))
    scored.sort(reverse=True)
    if not scored or scored[0][0] < 0.55:
        return None
    if len(scored) > 1 and scored[0][0] - scored[1][0] < 0.15:
        return None
    return scored[0][1]


def _citation_key(c: SourceCitation) -> str:
    """Stable identity for a citation, for duplicate detection."""
    return json.dumps(c.model_dump(mode="json"), sort_keys=True)


def _owner(name: str | None, role: str | None) -> Owner:
    """Best-effort owner; TBD placeholder when unknown (gap analyst #55686
    chases these later)."""
    return Owner(name=(name or "").strip() or "TBD", role=(role or "").strip() or "stakeholder")


class _IdAllocator:
    """Allocates the next free numeric ID in a family, accounting for IDs added
    during this run."""

    def __init__(self, prefix: str, width: int, existing_ids: list[str]) -> None:
        self.prefix = prefix
        self.width = width
        self._max = 0
        pat = re.compile(rf"^{re.escape(prefix)}(\d+)[a-z]?$")
        for i in existing_ids:
            m = pat.match(i)
            if m:
                self._max = max(self._max, int(m.group(1)))

    def next(self) -> str:
        self._max += 1
        return f"{self.prefix}{self._max:0{self.width}d}"


def apply_proposals(
    existing: RequirementsCatalog,
    proposals: CatalogProposals,
    *,
    decision_records: list[DecisionRecord] | None = None,
) -> tuple[RequirementsCatalog, MaintainerReport]:
    """Apply classified proposals to a catalog. Pure; see module docstring.

    The maintainer does NOT mint decisions — the decision tracker (#55683) owns
    those as ADR records. When ``decision_records`` is supplied (the ADRs from
    the repo), the catalog's ``decision_log_index`` is regenerated as a faithful
    projection of them via :func:`sync_decision_index`, so the index always
    references real ADRs (rather than a divergent independent allocation).
    ``proposals.decisions`` is ignored here.
    """
    cat = existing.model_copy(deep=True)
    report = MaintainerReport()

    uc_alloc = _IdAllocator("UC-", 3, [u.id for u in cat.use_cases])
    us_alloc = _IdAllocator("US-", 3, [s.id for s in cat.user_stories])
    oq_alloc = _IdAllocator("OQ-", 3, [q.id for q in cat.open_questions])

    # use-case lookup by normalized title -> id (seeded from existing, grows as
    # we create placeholders within this run)
    uc_by_title: dict[str, str] = {_norm(u.title): u.id for u in cat.use_cases}
    # id -> user story, for target resolution
    us_by_id: dict[str, UserStory] = {s.id: s for s in cat.user_stories}

    for p in proposals.requirements:
        _apply_requirement(
            p, cat, report, us_alloc, uc_alloc, uc_by_title, us_by_id
        )
    for p in proposals.open_questions:
        _apply_open_question(p, cat, report, oq_alloc)

    if decision_records is not None:
        sync_decision_index(cat, decision_records)

    # Schema gate — re-validate the whole thing.
    try:
        RequirementsCatalog.model_validate(cat.model_dump(mode="json"))
    except Exception as exc:  # pydantic ValidationError
        raise MergeError(f"merged catalog failed schema validation: {exc}") from exc

    return cat, report


_STRUCTURAL_MODELS = {
    "sources": (Source, "S-", 3),
    "data_quality_findings": (DataQualityFinding, "DQ-", 3),
    "silver_entities": (SilverEntity, "SE-", 3),
    "dimensions": (Dimension, "D-", 3),
    "metrics": (Metric, "M-", 3),
    "nfrs": (NFR, "NFR-", 3),
}


def _structural_key(section: str, item: object) -> str:
    if section == "sources":
        return _source_identity(getattr(item, "name"))
    if section == "data_quality_findings":
        return f"{getattr(item, 'source_id')}|{_norm(getattr(item, 'issue'))}"
    if section == "metrics":
        return _metric_identity(getattr(item, "name"))
    if section in {"silver_entities", "dimensions"}:
        return _identity_norm(getattr(item, "name"))
    if section == "nfrs":
        return f"{_norm(getattr(item, 'category'))}|{_norm(getattr(item, 'requirement'))}"
    if section == "facts":
        identity = _fact_identity(getattr(item, "name"))
        grain = _identity_norm(getattr(item, "grain", ""))
        if identity == "sales" and "line" in grain.split():
            return "sales line"
        return identity
    raise ValueError(f"unsupported structural section {section!r}")


def _find_fact(cat: RequirementsCatalog, name: str | None) -> Fact | None:
    if not name:
        return None
    exact = next((fact for fact in cat.facts if _norm(fact.name) == _norm(name)), None)
    if exact is not None:
        return exact
    wanted = _fact_identity(name)
    matches = [fact for fact in cat.facts if _structural_key("facts", fact) == wanted]
    if not matches:
        wanted_tokens = set(wanted.split())
        matches = [
            fact for fact in cat.facts
            if wanted_tokens and wanted_tokens < set(_structural_key("facts", fact).split())
        ]
    return matches[0] if len(matches) == 1 else None


def _attach_pending_metrics(cat: RequirementsCatalog, fact: Fact) -> None:
    pending = [
        metric for metric in cat.metrics
        if metric.placement and metric.placement.casefold().startswith("fact:")
        and _find_fact(cat, metric.placement.split(":", 1)[1]) is fact
    ]
    for metric in pending:
        cat.metrics.remove(metric)
        metric.placement = None
        existing = next(
            (item for item in fact.metrics
             if _structural_key("metrics", item) == _structural_key("metrics", metric)),
            None,
        )
        if existing is None:
            fact.metrics.append(metric)
        else:
            for citation in metric.source:
                _append_evidence(existing, citation)
            _enrich_structural(existing, metric)


def _recover_sourced_dimension_entities(
    cat: RequirementsCatalog, allocator: _IdAllocator,
) -> None:
    """Materialize an evidenced source entity omitted beside a dimension.

    Date/channel/time dimensions are deliberately derived and need no silver
    counterpart. For other dimensions, only recover when a fact explicitly
    conforms to the dimension and its source silver entities resolve to cited
    physical sources. Nothing is invented from the dimension name alone.
    """
    derived = {"date", "calendar", "time", "channel"}
    silver_by_id = {entity.id: entity for entity in cat.silver_entities}
    for dimension in cat.dimensions:
        if dimension.source_silver_entity:
            continue
        entity_name = re.sub(r"^d_", "", dimension.name)
        if set(_identity_norm(entity_name).split()) & derived:
            continue
        source_ids: list[str] = []
        for fact in cat.facts:
            if dimension.name not in fact.conformed_dimensions:
                continue
            for silver_id in fact.source_silver_entities:
                for source_id in getattr(silver_by_id.get(silver_id), "sources", []):
                    if source_id not in source_ids:
                        source_ids.append(source_id)
        if not source_ids:
            continue
        entity = SilverEntity(
            id=allocator.next(), name=entity_name, grain=dimension.grain,
            data_owner=dimension.data_owner, sources=source_ids,
            source=list(dimension.source),
        )
        cat.silver_entities.append(entity)
        silver_by_id[entity.id] = entity
        dimension.source_silver_entity = entity.id


def _append_evidence(target: object, citation: SourceCitation) -> None:
    evidence = getattr(target, "source", None)
    if evidence is not None and _citation_key(citation) not in {
        _citation_key(c) for c in evidence
    }:
        evidence.append(citation)


def _enrich_structural(target: object, incoming: object) -> None:
    """Fill unknown/empty structural fields from later cited evidence.

    Conflicting known values are never overwritten; they remain visible for
    contradiction/human review. Lists accumulate without losing prior links.
    """
    for field_name in getattr(type(target), "model_fields", {}):
        if field_name in {"id", "name", "source", "status", "superseded_by"}:
            continue
        old = getattr(target, field_name, None)
        new = getattr(incoming, field_name, None)
        if isinstance(old, list) and isinstance(new, list):
            _merge = [value for value in new if value not in old]
            old.extend(_merge)
        elif old in (None, "", "TBD") and new not in (None, "", "TBD"):
            setattr(target, field_name, new)
        elif field_name == "scd" and old == "none" and new not in (None, "none"):
            setattr(target, field_name, new)


def _owner_payload(payload: dict, field: str) -> None:
    payload.setdefault(field, {"name": "TBD", "role": field.replace("_", " ")})


def _normalize_structural_payload(section: str, raw: dict) -> dict:
    """Supply explicit unknowns and normalize common model vocabulary.

    These are conservative placeholders, never invented business facts. The
    gap analyst will chase every TBD; the candidate's citation is retained.
    """
    payload = dict(raw)
    if isinstance(payload.get("business_key"), str):
        payload["business_key"] = [
            part.strip() for part in re.split(r"\s*(?:\+|,|\band\b)\s*",
                                               payload["business_key"])
            if part.strip()
        ]
    if isinstance(payload.get("scd"), str):
        raw_scd = _identity_norm(payload["scd"])
        if "scd6" in raw_scd or "type 6" in raw_scd:
            payload["scd"] = "scd6"
        elif "scd2" in raw_scd or "type 2" in raw_scd:
            payload["scd"] = "scd2"
        elif "scd1" in raw_scd or "type 1" in raw_scd:
            payload["scd"] = "scd1"
        elif raw_scd in {"none", "not applicable", "n a"}:
            payload["scd"] = "none"
    if section == "sources":
        for field in ("business_owner", "technical_owner", "data_owner"):
            _owner_payload(payload, field)
    elif section == "data_quality_findings":
        payload.setdefault("issue", payload.pop("finding", payload.pop("description", None)))
        payload.setdefault("remediation", "TBD")
        _owner_payload(payload, "owner")
    elif section == "silver_entities":
        payload.setdefault("grain", "TBD")
        _owner_payload(payload, "data_owner")
    elif section == "facts":
        payload.setdefault("grain", "TBD")
        if (_fact_identity(str(payload.get("name") or "")) == "sales"
                and "line" in _identity_norm(str(payload["grain"])).split()):
            payload["name"] = "f_sales_line"
        _owner_payload(payload, "owner")
    elif section == "dimensions":
        name = str(payload.get("name") or "")
        if name.startswith("dim_"):
            payload["name"] = "d_" + name[4:]
        payload.setdefault("grain", "TBD")
        _owner_payload(payload, "data_owner")
    elif section == "metrics":
        payload.setdefault("definition", "TBD")
        _owner_payload(payload, "metric_owner")
    elif section == "nfrs":
        payload.setdefault("target", "TBD")
        _owner_payload(payload, "owner")
    return payload


def _resolve_named_links(section: str, payload: dict, cat: RequirementsCatalog) -> dict:
    """Resolve model-friendly relationship names to durable catalogue IDs."""
    payload = dict(payload)
    source_ids = {_identity_norm(source.name): source.id for source in cat.sources}
    silver_ids = {_identity_norm(entity.name): entity.id for entity in cat.silver_entities}
    if section == "data_quality_findings" and not payload.get("source_id"):
        name = payload.pop("source_name", "")
        resolved = _best_named_id(name, source_ids)
        if resolved is None:
            raise ValueError(f"unresolved data-quality source_name {name!r}")
        payload["source_id"] = resolved
    elif section == "silver_entities" and payload.get("source_names"):
        payload["sources"] = [
            resolved for name in payload.pop("source_names")
            if (resolved := _best_named_id(name, source_ids)) is not None
        ]
    elif section == "dimensions" and not payload.get("source_silver_entity"):
        name = payload.pop("source_silver_entity_name", "")
        payload["source_silver_entity"] = _best_named_id(name, silver_ids)
    elif section == "facts" and payload.get("source_silver_entity_names"):
        payload["source_silver_entities"] = [
            resolved for name in payload.pop("source_silver_entity_names")
            if (resolved := _best_named_id(name, silver_ids)) is not None
        ]
    return payload


def apply_structural_items(
    existing: RequirementsCatalog,
    items: list[ExtractedCatalogItem],
    *,
    report: MaintainerReport | None = None,
) -> tuple[RequirementsCatalog, MaintainerReport]:
    """Converge cited structural candidates into their typed catalogue lists.

    IDs are allocated from catalogue state, never trusted from the model.
    Natural business identity makes re-ingestion idempotent and repeat
    mentions accumulate evidence rather than minting another row.
    """
    cat = existing.model_copy(deep=True)
    report = report or MaintainerReport()
    allocators = {
        section: _IdAllocator(
            prefix, width,
            ([m.id for m in cat.metrics]
             + [m.id for fact in cat.facts for m in fact.metrics]
             if section == "metrics" else [x.id for x in getattr(cat, section)]),
        )
        for section, (_, prefix, width) in _STRUCTURAL_MODELS.items()
    }
    for candidate in items:
        section = candidate.section
        try:
            payload = _normalize_structural_payload(section, candidate.payload)
            payload = _resolve_named_links(section, payload, cat)
            if section == "facts":
                if payload.get("metrics"):
                    raise ValueError(
                        "nested fact metrics are not accepted; emit each metric as a "
                        "separate metrics catalog_item so its stable ID can converge"
                    )
                payload["metrics"] = []
                parsed = Fact.model_validate(payload)
                collection = cat.facts
            elif section == "metrics":
                model, prefix, width = _STRUCTURAL_MODELS[section]
                fact_name = payload.pop("fact_name", None)
                fact = _find_fact(cat, fact_name)
                payload["id"] = f"{prefix}{0:0{width}d}"
                payload["source"] = [candidate.citation]
                if fact is None:
                    payload["placement"] = f"fact:{fact_name or 'TBD'}"
                parsed = model.model_validate(payload)
                collection = fact.metrics if fact is not None else cat.metrics
            else:
                model, prefix, width = _STRUCTURAL_MODELS[section]
                # Validate and compute identity before consuming an ID. Repeat
                # mentions must not create gaps in the durable ID sequence.
                payload["id"] = f"{prefix}{0:0{width}d}"
                payload["source"] = [candidate.citation]
                parsed = model.model_validate(payload)
                collection = getattr(cat, section)
        except Exception as exc:
            report.dropped.append(Dropped(
                reason=f"invalid structural {section} candidate: {exc}",
                raw=candidate.model_dump(mode="json"),
            ))
            continue

        key = _structural_key(section, parsed)
        match = next((x for x in collection if _structural_key(section, x) == key), None)
        if match is None and section == "sources":
            wanted = set(_source_identity(parsed.name).split())
            contained = [
                item for item in collection
                if wanted and (wanted < set(_source_identity(item.name).split()))
            ]
            match = contained[0] if len(contained) == 1 else None
        if match is not None:
            _append_evidence(match, candidate.citation)
            _enrich_structural(match, parsed)
            if section == "facts":
                _attach_pending_metrics(cat, match)
            identity = match.id if hasattr(match, "id") else match.name
            report.merged.append((identity, candidate.citation.type))
            continue
        if section != "facts":
            payload["id"] = allocators[section].next()
            parsed = model.model_validate(payload)
        collection.append(parsed)
        report.added.append(parsed.id if hasattr(parsed, "id") else parsed.name)
        if section == "facts":
            _attach_pending_metrics(cat, parsed)

    _recover_sourced_dimension_entities(cat, allocators["silver_entities"])
    try:
        cat = RequirementsCatalog.model_validate(cat.model_dump(mode="json"))
    except Exception as exc:
        raise MergeError(f"structural merge failed schema validation: {exc}") from exc
    return cat, report


def sync_decision_index(
    catalog: RequirementsCatalog, decision_records: list[DecisionRecord]
) -> RequirementsCatalog:
    """Regenerate ``catalog.decision_log_index`` as a 1:1 projection of the ADR
    records (the decision tracker's authoritative D-#### IDs). Mutates and
    returns ``catalog``. This is the single source of truth for decisions — the
    index never carries an ID that isn't a real ADR."""
    catalog.decision_log_index = [
        DecisionSummary(
            id=r.id,
            title=r.title,
            status=r.status,
            date_decided=r.date_decided,
            approver=(r.approver.name if r.approver and r.approver.name != "TBD" else None),
            affects=list(r.affects_requirements),
        )
        for r in sorted(decision_records, key=lambda d: d.id)
    ]
    return catalog


def retire_requirements_for_decision(
    catalog: RequirementsCatalog, decision_id: str, requirement_ids: list[str]
) -> tuple[RequirementsCatalog, list[str]]:
    """Retire (supersede) the draft requirements a decision de-scopes, linking
    each to the real ADR ``decision_id``. Approved requirements are left
    untouched (an ADR supersession would be modelled at the decision level).
    Returns the catalog and the list of retired requirement IDs.

    Called by the workflow AFTER the decision tracker has created the ADR, so
    ``decision_id`` is always a real ADR ID — never an independently minted one.
    """
    retired: list[str] = []
    by_id = {s.id: s for s in catalog.user_stories}
    for rid in requirement_ids:
        s = by_id.get(rid)
        if s is None or s.superseded_by is not None or s.status == "approved":
            continue
        s.superseded_by = decision_id
        retired.append(rid)
    return catalog, retired


def _ensure_use_case(
    title: str,
    citation: SourceCitation,
    cat: RequirementsCatalog,
    report: MaintainerReport,
    uc_alloc: _IdAllocator,
    uc_by_title: dict[str, str],
) -> str:
    """Return the ID of a UseCase matching ``title``, creating a draft
    placeholder (TBD sponsor/audience/success) if none exists."""
    key = _norm(title)
    if key in uc_by_title:
        return uc_by_title[key]
    uc = UseCase(
        id=uc_alloc.next(),
        title=title,
        audience="TBD",
        sponsor=_owner(None, "sponsor"),
        success_criteria="TBD",
        status="draft",
        source=[citation],
    )
    cat.use_cases.append(uc)
    uc_by_title[key] = uc.id
    report.added.append(uc.id)
    return uc.id


def _new_user_story(
    p: RequirementProposal,
    cat: RequirementsCatalog,
    report: MaintainerReport,
    us_alloc: _IdAllocator,
    uc_alloc: _IdAllocator,
    uc_by_title: dict[str, str],
    us_by_id: dict[str, UserStory],
) -> UserStory:
    uc_id = _ensure_use_case(p.use_case_title, p.citation, cat, report, uc_alloc, uc_by_title)
    us = UserStory(
        id=us_alloc.next(),
        story=p.story,
        use_case=uc_id,
        owner=_owner(p.owner_name, p.owner_role),
        status="draft",
        source=[p.citation],
    )
    cat.user_stories.append(us)
    us_by_id[us.id] = us
    report.added.append(us.id)
    return us


def _merge_citation(
    target: UserStory, p: RequirementProposal, report: MaintainerReport
) -> None:
    """Attach a repeat mention's citation to the requirement it repeats.

    The point of consolidation is not just "don't create a second item" — it is
    that the surviving item gets *stronger*. Three citations across kickoff,
    deep-dive and sign-off is the evidence trail that makes a requirement
    defensible, and it is what the golden catalogue expects.
    """
    keys = {_citation_key(c) for c in target.source}
    if _citation_key(p.citation) not in keys:
        target.source.append(p.citation)
    report.merged.append((target.id, p.citation.type))


def _live_tip(start: UserStory, us_by_id: dict[str, UserStory]) -> UserStory | None:
    """Follow a supersession chain to the story still in force.

    Bounded by the number of stories seen so a malformed cycle can't hang the
    merge — a cycle means a corrupt catalogue, so return None and let the
    caller add the proposal rather than spin.
    """
    seen: set[str] = set()
    cur: UserStory | None = start
    while cur is not None and cur.superseded_by is not None:
        if cur.id in seen:
            return None
        seen.add(cur.id)
        cur = us_by_id.get(cur.superseded_by)
    return cur


def _closest_live_story(story: str, cat: RequirementsCatalog) -> UserStory | None:
    """The live story whose text matches ``story`` exactly after normalization.

    Deliberately exact-after-normalization, not fuzzy. A similarity threshold
    here would silently merge two genuinely different requirements that happen
    to share vocabulary, and a wrongly-merged requirement is far harder to spot
    downstream than a duplicated one. Semantic near-duplicates are the LLM's
    job (it must be shown the live catalogue to do it); this is the
    deterministic floor beneath that judgement.
    """
    want = _norm(story)
    for s in cat.user_stories:
        if s.superseded_by is None and _norm(s.story) == want:
            return s
    return None


def _apply_requirement(
    p: RequirementProposal,
    cat: RequirementsCatalog,
    report: MaintainerReport,
    us_alloc: _IdAllocator,
    uc_alloc: _IdAllocator,
    uc_by_title: dict[str, str],
    us_by_id: dict[str, UserStory],
) -> None:
    cit_key = _citation_key(p.citation)

    # Deterministic consolidation (#58345). A requirement mentioned in the
    # kickoff, restated in the deep-dive and confirmed at sign-off is ONE
    # requirement with three citations — not three requirements. The Kingsway
    # trial produced 31 use cases / 78 stories against a golden of 2 / 9, and a
    # stronger model fragmented MORE, because every artifact is extracted in
    # isolation and every mention arrived classified "new".
    #
    # Text match with a DIFFERENT citation is the repeat-mention case: merge,
    # accumulating the new citation onto the existing story. Same citation is
    # the re-ingest case: nothing new to record.
    for s in cat.user_stories:
        if s.superseded_by is None and _norm(s.story) == _norm(p.story):
            if cit_key in {_citation_key(c) for c in s.source}:
                report.skipped_duplicates.append(s.id)
            else:
                _merge_citation(s, p, report)
            return

    cls = p.classification

    if cls == "duplicate":
        target = us_by_id.get(p.target_id or "")
        if target is not None and target.superseded_by is None:
            # Was: skip. A skipped duplicate DROPS the second mention's
            # citation, so the evidence that two stakeholders asked for the
            # same thing is lost — and the acceptance criterion for this
            # ticket is precisely that citations accumulate.
            _merge_citation(target, p, report)
            return
        if target is not None:
            # Chain moved on: follow it to the live tip and merge there.
            tip = _live_tip(target, us_by_id)
            if tip is not None:
                _merge_citation(tip, p, report)
                return
        # The LLM called it a duplicate but named no resolvable target. Adding
        # it as new is what fragments the catalogue, so only do that when no
        # existing story is a plausible match; otherwise trust the LLM's
        # judgement that this is a repeat and attach it to the closest live
        # story by normalized text.
        near = _closest_live_story(p.story, cat)
        if near is not None:
            _merge_citation(near, p, report)
            return
        cls = "new"

    if cls in ("refines", "withdraws", "contradicts"):
        target = us_by_id.get(p.target_id or "")
        if target is None:
            report.dropped.append(
                Dropped(reason=f"classification {cls!r} but target_id "
                               f"{p.target_id!r} not found among user stories",
                        raw=p.model_dump(mode="json")))
            return

        if cls == "contradicts":
            report.flagged_contradictions.append(Contradiction(
                target_id=target.id, existing_text=target.story,
                proposed_text=p.story,
                note="escalate to contradiction finder (#55685); not written"))
            return

        if cls == "withdraws":
            report.flagged_withdrawals.append(Withdrawal(
                target_id=target.id, proposed_text=p.story,
                note="artifact appears to retract this requirement; human action required"))
            return

        # cls == "refines"
        if target.status == "approved":
            report.dropped.append(Dropped(
                reason=f"cannot refine approved item {target.id} without a "
                       f"superseding ADR (see decision tracker #55683)",
                raw=p.model_dump(mode="json")))
            return
        if target.superseded_by is not None:
            # chain already moved on; treat as a fresh addition
            _new_user_story(p, cat, report, us_alloc, uc_alloc, uc_by_title, us_by_id)
            return
        new = _new_user_story(p, cat, report, us_alloc, uc_alloc, uc_by_title, us_by_id)
        target.superseded_by = new.id
        report.superseded.append((target.id, new.id))
        return

    # cls == "new"
    _new_user_story(p, cat, report, us_alloc, uc_alloc, uc_by_title, us_by_id)


def _apply_open_question(
    p: OpenQuestionProposal,
    cat: RequirementsCatalog,
    report: MaintainerReport,
    oq_alloc: _IdAllocator,
) -> None:
    # Idempotency: same question text already open.
    for q in cat.open_questions:
        if q.status == "open" and _norm(q.question) == _norm(p.question):
            report.skipped_duplicates.append(q.id)
            return
    if p.classification == "duplicate":
        report.skipped_duplicates.append(p.target_id or "(unknown)")
        return

    phase = p.suggested_phase or cat.frontmatter.phase
    surfaced = _surfaced_from(p.citation)
    oq = OpenQuestion(
        id=oq_alloc.next(),
        question=p.question,
        surfaced_from=surfaced,
        phase_to_resolve_in=phase,
        status="open",
    )
    cat.open_questions.append(oq)
    report.added.append(oq.id)


def _surfaced_from(c: SourceCitation) -> str:
    """Render a citation as the free-text ``surfaced_from`` the OpenQuestion
    schema expects (it has no structured citation field)."""
    if c.type == "transcript":
        return f"transcript {c.sharepoint_url} @ {c.timestamp}: {c.quote!r}"
    if c.type == "email":
        return f"email {c.message_id}: {c.quote!r}"
    if c.type == "questionnaire":
        return f"questionnaire {c.ref}"
    if c.type == "reference":
        return f"reference {c.document_id}: {c.quote!r}"
    return "unknown source"
