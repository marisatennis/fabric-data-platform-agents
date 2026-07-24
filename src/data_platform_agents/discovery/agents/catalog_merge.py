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

from ..schemas import (
    DecisionRecord,
    OpenQuestion,
    Owner,
    RequirementsCatalog,
    SourceCitation,
    UseCase,
    UserStory,
)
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


class MergeError(ValueError):
    """The merged catalog failed schema validation — indicates a merge bug."""


def _norm(text: str) -> str:
    return _WS_RE.sub(" ", text or "").strip().casefold()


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
