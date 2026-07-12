# Catalog maintainer (#55684) — apply-model design sketch

Shared across both options:

- `CatalogMaintainer(BaseAgent)`, name `DiscoveryCatalogMaintainer`. Input: an
  `ExtractionResult` (from #55682) + an `EngagementRepo`. Output: updated
  `RequirementsCatalog` written via `repo.write_catalog(...)` with
  `prompt_version` / `model` / `input_hashes` (hashes derived from the
  extraction's `artifact_ref` + item ids), plus a `MaintainerReport`
  (`added`, `skipped`, `flagged_contradictions`, `dropped`).
- **Owners**: best-effort — infer name from the artifact (e.g. the speaker who
  stated it / `decided_by`), role from `suggested_owner_role`; else
  `Owner(name="TBD", role=<role or "stakeholder">)`. Draft status only; the
  gap analyst (#55686) chases unfilled owners.
- **Mapping** (LLM, same per-item lenient-validate pattern as the extractor):
  stated/implied requirement → `UserStory` (+ a `UseCase` when none fits);
  open question → `OpenQuestion`; decision → `DecisionSummary` index row only
  (the authoritative ADR is the decision tracker's job, #55683). NFR/Source
  only when the artifact clearly states them.
- **Citations carry over** verbatim from the extracted item — the catalog
  item's `source` = the extracted item's citation. The approved-needs-citation
  invariant is already enforced by the schema.

---

## Option A — additions-only + deterministic merge  (recommended)

The LLM only ever proposes **new draft items** (never rewrites existing ones).
A deterministic merger does all the discipline.

```python
# discovery/agents/catalog_merge.py
@dataclass
class MergeReport:
    added: list[str]                 # new catalog ids
    skipped_duplicates: list[str]    # idempotent re-runs
    flagged_contradictions: list[Contradiction]   # escalate to #55685

def merge_additions(existing: RequirementsCatalog,
                    additions: CatalogAdditions) -> tuple[RequirementsCatalog, MergeReport]:
    cat = existing.model_copy(deep=True)
    for fam, items in additions.by_family():
        for proposal in items:
            # 1. idempotency: same citation set + normalized text already present?
            if _already_present(cat, fam, proposal):
                report.skipped_duplicates.append(...); continue
            # 2. contradiction: same normalized subject, conflicting text -> DON'T write
            if (clash := _find_conflict(cat, fam, proposal)):
                report.flagged_contradictions.append(Contradiction(proposal, clash)); continue
            # 3. allocate next free id (UC-/US-/S-/OQ-/NFR-), resolve temp use_case refs
            item = _materialize(proposal, next_id(cat, fam))
            cat.append(fam, item)            # NEVER touches existing items
    RequirementsCatalog.model_validate(cat.model_dump())   # 4. schema gate
    return cat, report
```

- **Preserves approved by construction** — existing items are never mutated or
  removed; only appends happen.
- **Idempotent** — re-applying the same extraction is a no-op (all skipped).
- **Contradictions escalate** — never silently overwrite; hand to #55685.
- **Limitation**: can't *upgrade* an existing draft's wording. A re-extraction
  with better phrasing becomes either a skip (if ~same) or a flagged near-dup.
  Mitigation: a later "draft refinement" pass (follow-up ticket) or human edit.
- Trivially unit-testable: merge is pure, no LLM in the discipline path.

## Option B — LLM proposes full catalog + diff-guard

The LLM rewrites the whole catalog from (current + extraction); a guard rejects
illegal diffs.

```python
# discovery/agents/catalog_diffguard.py
def guard_diff(existing: RequirementsCatalog,
               proposed: RequirementsCatalog) -> DiffReport:
    violations = []
    ex = index_by_id(existing)
    for item in approved_items(ex):
        if item.id not in index_by_id(proposed) or proposed[item.id] != item:
            violations.append(ApprovedItemAltered(item.id))   # reject
    for item_id in ex.draft_ids - proposed.ids:
        report.dropped_drafts.append(item_id)                 # warn (precision)
    RequirementsCatalog.model_validate(proposed.model_dump()) # schema gate
    if violations: raise GuardViolation(violations)
    return proposed, report
```

- **More flexible** — can refine existing drafts in place.
- **Riskier** — the model can silently drop/alter/merge items; "preserve
  approved" is enforced by *comparison*, and semantic contradiction detection
  is hard at the diff level (the model may have already merged the conflict
  away). Higher regression surface, harder to test (LLM in the core path).

---

## Recommendation

**Option A for v1.** It matches the ticket's "high precision / preserves
existing approved items / refuses contradicting writes" by *construction*
rather than by after-the-fact comparison, it's deterministic and fully
unit-testable, and it keeps the LLM confined to the fuzzy mapping step where a
human reviews the result anyway. Draft-refinement (B's main upside) is a
clean follow-up ticket, not a v1 requirement.
