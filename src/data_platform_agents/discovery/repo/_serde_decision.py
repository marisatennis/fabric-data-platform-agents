"""Decision-record serde.

The decision record is frontmatter-shaped — every field the agent reasons over
lives in the YAML at the top. The Markdown body (Context / Options considered
/ Decision / Rationale / Consequences) is prose for humans and is preserved
verbatim on round-trip.

ID inferred from filename if not present in frontmatter (template uses
``D-NNNN`` placeholder; we want the filename to be authoritative).
"""

from __future__ import annotations

from pathlib import Path

from ..schemas import DecisionRecord
from . import frontmatter


def loads(text: str) -> tuple[DecisionRecord, str]:
    """Parse a decision-record Markdown document.

    Returns ``(record, body)`` where ``body`` is the prose under the frontmatter
    (Context / Options / etc.) — opaque to the schema, preserved on dumps.
    """
    fm, body = frontmatter.split(text)
    record = DecisionRecord.model_validate(fm)
    return record, body


def dumps(record: DecisionRecord, body: str = "") -> str:
    """Serialise a decision record back to a Markdown document.

    ``body`` is emitted verbatim under the frontmatter. Callers that read the
    file with ``loads`` and want round-trip stability should pass the body
    they received back in.
    """
    fm = record.model_dump(
        mode="json",
        exclude_none=True,
        by_alias=True,
    )
    return frontmatter.join(fm, body)


def load_file(path: Path) -> tuple[DecisionRecord, str]:
    return loads(path.read_text(encoding="utf-8"))


def dump_file(path: Path, record: DecisionRecord, body: str = "") -> None:
    path.write_text(dumps(record, body), encoding="utf-8")
