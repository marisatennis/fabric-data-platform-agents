"""Proposed-backlog schema (Planning stage).

The Planning agent produces a :class:`ProposedBacklog` — an ADO work-item tree
(Epic → Feature → Task) that is **not yet created in ADO**. It is shown for human
approval (website preview / CLI) and only then written to ADO.

Design decisions (see docs/WORKFLOW.md):
- **Epic = the data product** — the thing being built and the link point. The
  engagement is ambient context (ADO area path), not a level or a tag.
- **Feature = an activity** — design / build / test.
- **Task = an individual work item.**
- Links to requirements / entities / mapping files are carried as **relations**,
  not tags. Tags are kept minimal (deferred by decision).
"""

from __future__ import annotations

import collections
from collections.abc import Iterator
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

WorkItemType = Literal["Epic", "Feature", "Task"]

#: What a relation points at. Carried instead of tags so links survive into ADO
#: as work-item relations.
RelationKind = Literal[
    "requirement",   # a catalogue item (UC-/US-/M-…)
    "entity",        # a logical entity (d_*/f_*)
    "source",        # a source system (S-…)
    "mapping_file",  # a rendered mapping .md path
    "decision",      # an ADR / decision id
    "predecessor",   # a local work-item ref that must complete first
]


class ProposedRelation(BaseModel):
    """A typed link the work item should carry (→ ADO work-item relation)."""

    model_config = ConfigDict(extra="ignore", str_strip_whitespace=True)

    kind: RelationKind
    ref: str = Field(
        min_length=1,
        description="Catalogue id, entity id, file path, or local work-item ref",
    )
    note: str | None = None


class ProposedWorkItem(BaseModel):
    """One proposed ADO work item, with its children (before ADO ids exist)."""

    model_config = ConfigDict(extra="ignore", str_strip_whitespace=True)

    type: WorkItemType
    title: str = Field(min_length=1)
    description: str | None = None
    #: Kept minimal by decision — the epic + relations carry the real links.
    tags: list[str] = Field(default_factory=list)
    relations: list[ProposedRelation] = Field(default_factory=list)
    #: Local handle for cross-referencing before ADO assigns ids.
    ref: str | None = None
    children: list[ProposedWorkItem] = Field(default_factory=list)

    def walk(self) -> Iterator[ProposedWorkItem]:
        """Depth-first over this item and all descendants."""
        yield self
        for child in self.children:
            yield from child.walk()


class ProposedBacklog(BaseModel):
    """The full proposed backlog for one engagement — a forest of epics."""

    model_config = ConfigDict(extra="ignore", str_strip_whitespace=True)

    #: Ambient engagement context — becomes the ADO area path, not a work item.
    engagement: str = Field(min_length=1)
    epics: list[ProposedWorkItem] = Field(default_factory=list)

    def flatten(self) -> list[ProposedWorkItem]:
        return [item for epic in self.epics for item in epic.walk()]

    def counts(self) -> dict[str, int]:
        c: collections.Counter[str] = collections.Counter(
            item.type for item in self.flatten()
        )
        return {t: c.get(t, 0) for t in ("Epic", "Feature", "Task")}
