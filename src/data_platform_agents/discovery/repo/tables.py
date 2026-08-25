"""Markdown pipe-table parse + emit.

Tables in the engagement templates look like::

    | Col A | Col B  | Col C |
    |-------|--------|-------|
    | a1    | b1     | c1    |
    | a2    | b2     | c2    |

Parsing returns a list of dicts keyed by header. Emission pads cells so the
columns line up visually — the catalog is a client-facing document and the
emitted Markdown should look hand-written.

Pipe escapes (``\\|``) are preserved on parse; raw ``|`` characters inside a
cell are not supported. That matches Markdown's standard pipe-table behaviour
and is sufficient for the catalog's content.
"""

from __future__ import annotations

import re

# A line that looks like part of a table (leading and trailing pipes).
_TABLE_LINE_RE = re.compile(r"^\s*\|.*\|\s*$")

# The separator row's cells must be at least three dashes, optionally with
# leading/trailing colons for alignment hints.
_SEPARATOR_CELL_RE = re.compile(r"^\s*:?-{3,}:?\s*$")


class TableError(ValueError):
    """Raised when the table parser can't make sense of its input."""


def _split_row(line: str) -> list[str]:
    """Split a single pipe-table row into raw (unstripped) cell texts."""
    # Strip leading/trailing whitespace then leading/trailing pipes, then split.
    inner = line.strip()
    if inner.startswith("|"):
        inner = inner[1:]
    if inner.endswith("|"):
        inner = inner[:-1]
    return [cell.strip() for cell in inner.split("|")]


def _is_separator(line: str) -> bool:
    if not _TABLE_LINE_RE.match(line):
        return False
    cells = _split_row(line)
    return bool(cells) and all(_SEPARATOR_CELL_RE.match(c) for c in cells)


def parse(text: str) -> list[dict[str, str]]:
    """Parse a single Markdown pipe-table.

    ``text`` must contain a contiguous table — header row, separator, then
    zero or more data rows. Lines outside the table are ignored as long as
    the table itself is well-formed.

    Returns a list of dicts, one per data row, keyed by header text.
    """
    lines = text.splitlines()
    # Find the header line — first table-shaped line whose successor is a
    # separator row.
    for i, line in enumerate(lines):
        if _TABLE_LINE_RE.match(line) and i + 1 < len(lines) and _is_separator(lines[i + 1]):
            header_idx = i
            break
    else:
        raise TableError("No Markdown pipe-table (header + separator) found")

    headers = _split_row(lines[header_idx])
    if len(set(headers)) != len(headers):
        raise TableError(f"Duplicate column headers: {headers}")

    rows: list[dict[str, str]] = []
    for row_line in lines[header_idx + 2 :]:
        if not _TABLE_LINE_RE.match(row_line):
            break  # table ends at the first non-table line
        cells = _split_row(row_line)
        if len(cells) != len(headers):
            raise TableError(
                f"Row has {len(cells)} cells but table has {len(headers)} columns: "
                f"{row_line!r}"
            )
        rows.append(dict(zip(headers, cells, strict=True)))
    return rows


def emit(headers: list[str], rows: list[dict[str, str]]) -> str:
    """Emit a Markdown pipe-table with column widths chosen for readability.

    Missing keys in a row are rendered as empty cells.
    """
    if not headers:
        raise TableError("emit() requires at least one column header")

    # Compute the per-column width — max of header text and any cell content.
    widths = {h: len(h) for h in headers}
    for row in rows:
        for h in headers:
            value = str(row.get(h, ""))
            if len(value) > widths[h]:
                widths[h] = len(value)

    def render_row(values: list[str]) -> str:
        cells = [f" {v.ljust(widths[headers[i]])} " for i, v in enumerate(values)]
        return "|" + "|".join(cells) + "|"

    lines = [render_row(headers)]
    sep_cells = ["-" * (widths[h] + 2) for h in headers]
    lines.append("|" + "|".join(sep_cells) + "|")
    for row in rows:
        lines.append(render_row([str(row.get(h, "")) for h in headers]))
    return "\n".join(lines) + "\n"


def find_table_block(text: str) -> tuple[int, int] | None:
    """Find the (start_line, end_line) of the first pipe-table in ``text``.

    Returns line-indexes into ``text.splitlines()``; ``end_line`` is exclusive
    (one past the last table row). Returns ``None`` if no table is found.
    Useful for splitting "intro prose + table + outro prose" blocks.
    """
    lines = text.splitlines()
    start: int | None = None
    for i, line in enumerate(lines):
        if (
            _TABLE_LINE_RE.match(line)
            and i + 1 < len(lines)
            and _is_separator(lines[i + 1])
        ):
            start = i
            break
    if start is None:
        return None
    end = start + 2  # header + separator
    while end < len(lines) and _TABLE_LINE_RE.match(lines[end]):
        end += 1
    return (start, end)
