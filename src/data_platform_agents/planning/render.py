"""Human-readable preview of a proposed backlog (for the CLI approval gate)."""

from __future__ import annotations

from .schemas.backlog import ProposedBacklog


def render_backlog(backlog: ProposedBacklog) -> str:
    """Render the proposed backlog as an indented tree for terminal review."""
    counts = backlog.counts()
    lines = [
        f"Engagement: {backlog.engagement}",
        f"Backlog: {counts['Epic']} epics · {counts['Feature']} features · "
        f"{counts['Task']} tasks",
        "",
    ]
    for epic in backlog.epics:
        lines.append(f"■ Epic  {epic.title}")
        for feature in epic.children:
            lines.append(f"  ▸ Feature  {feature.title}")
            for task in feature.children:
                mapping = next(
                    (r.ref for r in task.relations if r.kind == "mapping_file"), None
                )
                suffix = f"   ↳ {mapping}" if mapping else ""
                lines.append(f"    • {task.title}{suffix}")
        lines.append("")
    return "\n".join(lines).rstrip() + "\n"
