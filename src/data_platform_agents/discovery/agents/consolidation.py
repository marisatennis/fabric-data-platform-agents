"""Guarded final catalogue consolidation.

The model may propose semantic groups; this module alone applies them. It
never deletes rows, never retires confirmed/approved evidence, and preserves
all links and citations on the surviving canonical story.
"""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field, model_validator

from ..schemas import RequirementsCatalog, SourceCitation


class ConsolidationGroup(BaseModel):
    model_config = ConfigDict(extra="ignore", str_strip_whitespace=True)
    canonical_id: str
    member_ids: list[str] = Field(min_length=1)
    rationale: str = Field(min_length=1)

    @model_validator(mode="after")
    def _canonical_is_not_a_member(self):
        if self.canonical_id in self.member_ids:
            raise ValueError("canonical_id must not appear in member_ids")
        if len(self.member_ids) != len(set(self.member_ids)):
            raise ValueError("member_ids must be unique")
        return self


class ConsolidationPlan(BaseModel):
    model_config = ConfigDict(extra="ignore")
    use_case_groups: list[ConsolidationGroup] = Field(default_factory=list)
    story_groups: list[ConsolidationGroup] = Field(default_factory=list)


class ConsolidationReport(BaseModel):
    model_config = ConfigDict(extra="ignore")
    superseded_use_cases: list[tuple[str, str]] = Field(default_factory=list)
    superseded_stories: list[tuple[str, str]] = Field(default_factory=list)
    reassigned_stories: list[tuple[str, str, str]] = Field(default_factory=list)
    rejected: list[str] = Field(default_factory=list)

    @property
    def wrote_anything(self) -> bool:
        return bool(self.superseded_use_cases or self.superseded_stories)


def _merge_unique(target: list, incoming: list) -> None:
    for value in incoming:
        if value not in target:
            target.append(value)


def _merge_citations(target: list[SourceCitation], incoming: list[SourceCitation]) -> None:
    keys = {repr(item.model_dump(mode="json")) for item in target}
    for citation in incoming:
        key = repr(citation.model_dump(mode="json"))
        if key not in keys:
            target.append(citation)
            keys.add(key)


def apply_consolidation(
    existing: RequirementsCatalog, plan: ConsolidationPlan,
) -> tuple[RequirementsCatalog, ConsolidationReport]:
    """Apply an explicit semantic consolidation plan with audit-safe guards."""
    cat = existing.model_copy(deep=True)
    report = ConsolidationReport()
    stories = {story.id: story for story in cat.user_stories}
    use_cases = {use_case.id: use_case for use_case in cat.use_cases}

    claimed_stories: set[str] = set()
    for group in plan.story_groups:
        canonical = stories.get(group.canonical_id)
        if canonical is None or canonical.superseded_by is not None:
            report.rejected.append(f"story canonical {group.canonical_id} is not live")
            continue
        for member_id in group.member_ids:
            if member_id in claimed_stories:
                report.rejected.append(f"story {member_id} appears in multiple groups")
                continue
            claimed_stories.add(member_id)
            member = stories.get(member_id)
            if member is None or member.superseded_by is not None:
                report.rejected.append(f"story member {member_id} is not live")
                continue
            if member.status != "draft":
                report.rejected.append(
                    f"story member {member_id} is {member.status}; human approval required")
                continue
            _merge_citations(canonical.source, member.source)
            _merge_unique(canonical.linked_sources, member.linked_sources)
            _merge_unique(canonical.linked_metrics, member.linked_metrics)
            _merge_unique(canonical.linked_decisions, member.linked_decisions)
            member.superseded_by = canonical.id
            report.superseded_stories.append((member.id, canonical.id))

    claimed_use_cases: set[str] = set()
    for group in plan.use_case_groups:
        canonical = use_cases.get(group.canonical_id)
        if canonical is None or canonical.superseded_by is not None:
            report.rejected.append(f"use-case canonical {group.canonical_id} is not live")
            continue
        for member_id in group.member_ids:
            if member_id in claimed_use_cases:
                report.rejected.append(f"use case {member_id} appears in multiple groups")
                continue
            claimed_use_cases.add(member_id)
            member = use_cases.get(member_id)
            if member is None or member.superseded_by is not None:
                report.rejected.append(f"use-case member {member_id} is not live")
                continue
            if member.status != "draft":
                report.rejected.append(
                    f"use-case member {member_id} is {member.status}; human approval required")
                continue
            for story in cat.user_stories:
                if story.use_case == member.id and story.superseded_by is None:
                    old = story.use_case
                    story.use_case = canonical.id
                    report.reassigned_stories.append((story.id, old, canonical.id))
            _merge_citations(canonical.source, member.source)
            _merge_unique(canonical.linked_decisions, member.linked_decisions)
            member.superseded_by = canonical.id
            report.superseded_use_cases.append((member.id, canonical.id))

    cat = RequirementsCatalog.model_validate(cat.model_dump(mode="json"))
    return cat, report
