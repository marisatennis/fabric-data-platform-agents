"""Create an approved backlog in Azure DevOps (Planning stage).

The **gated** half of planning: only call :func:`create_backlog_in_ado` after a
human has approved the :class:`ProposedBacklog` (website button / CLI). It walks
the Epic → Feature → Task tree and creates each work item with the correct parent
link, via the build suite's ``ADOClient.create_work_item``.

Relations (to requirements / entities / mapping files) are carried into the work
item's description — they aren't ADO work items, so they can't be first-class
work-item links; promoting the mapping-file link to an artifact link is a
follow-up.
"""

from __future__ import annotations

from typing import Any, Protocol

from .schemas.backlog import ProposedBacklog, ProposedWorkItem


class WorkItemCreator(Protocol):
    """The single method this module needs — satisfied by ``ADOClient`` and by a
    test fake, so creation is unit-testable without a live ADO connection."""

    def create_work_item(
        self,
        title: str,
        work_item_type: str = "User Story",
        description: str | None = None,
        area_path: str | None = None,
        tags: list[str] | None = None,
        parent_id: int | None = None,
        **kwargs: Any,
    ) -> Any:  # returns an object with an ``id`` attribute
        ...


def _describe(item: ProposedWorkItem) -> str | None:
    lines: list[str] = []
    if item.description:
        lines.append(item.description)
    if item.relations:
        lines.append("")
        lines.append("Links:")
        for r in item.relations:
            suffix = f" ({r.note})" if r.note else ""
            lines.append(f"- {r.kind}: {r.ref}{suffix}")
    return "\n".join(lines) or None


def create_backlog_in_ado(
    backlog: ProposedBacklog,
    client: WorkItemCreator,
    *,
    area_path: str | None = None,
) -> dict[str, int]:
    """Create the approved backlog in ADO. Returns a map of item ``ref`` → work-item id.

    ⚠️ Gated: call only after the proposed backlog has been approved.
    """
    created: dict[str, int] = {}

    def _create(item: ProposedWorkItem, parent_id: int | None) -> None:
        work_item = client.create_work_item(
            title=item.title,
            work_item_type=item.type,
            description=_describe(item),
            area_path=area_path,
            tags=item.tags or None,
            parent_id=parent_id,
        )
        wid = work_item.id
        created[item.ref or item.title] = wid
        for child in item.children:
            _create(child, wid)

    for epic in backlog.epics:
        _create(epic, None)
    return created
