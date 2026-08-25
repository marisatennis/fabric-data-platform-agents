"""Per-format text extraction for reference documents.

Each reader returns a plain-text representation the extractor sub-agent can
include in its prompt. The structure is preserved enough to be useful (table
rows, sheet boundaries, page numbers) without trying to be faithful to the
original formatting.

No OCR. PDFs with image-only content come back empty — that's a v1 limit;
clients can export to OCR'd PDF or send a .docx if they need the content
parsed.
"""

from __future__ import annotations

import csv as _csv
from pathlib import Path

from .manifest import ContentType


def read_txt(path: Path) -> str:
    return path.read_text(encoding="utf-8")


def read_csv(path: Path) -> str:
    """Render a CSV as a simple Markdown-ish table block."""
    lines: list[str] = []
    with path.open(encoding="utf-8", newline="") as fh:
        reader = _csv.reader(fh)
        for i, row in enumerate(reader):
            if i == 0:
                lines.append("| " + " | ".join(row) + " |")
                lines.append("|" + "|".join("---" for _ in row) + "|")
            else:
                lines.append("| " + " | ".join(row) + " |")
    return "\n".join(lines)


def read_docx(path: Path) -> str:
    """Walk paragraphs and tables in document order.

    Tables are rendered as ``| cell | cell |`` rows; paragraphs are emitted
    as-is. Empty paragraphs are kept as blank lines for readability.
    """
    import docx  # local import — keeps the dep optional at module-load time

    doc = docx.Document(str(path))
    parts: list[str] = []
    # python-docx exposes the document body in order, but to interleave
    # paragraphs + tables we walk the underlying XML elements.
    for element in doc.element.body.iterchildren():
        tag = element.tag.split("}", 1)[-1]  # strip namespace
        if tag == "p":
            text = "".join(node.text or "" for node in element.iter() if node.tag.endswith("}t"))
            parts.append(text)
        elif tag == "tbl":
            # Find the parent Table via python-docx
            for table in doc.tables:
                if table._element is element:
                    parts.append(_render_docx_table(table))
                    break
    return "\n".join(parts).strip()


def _render_docx_table(table) -> str:
    lines: list[str] = []
    rows = [
        ["".join(p.text for p in cell.paragraphs).strip() for cell in row.cells]
        for row in table.rows
    ]
    if not rows:
        return ""
    lines.append("| " + " | ".join(rows[0]) + " |")
    lines.append("|" + "|".join("---" for _ in rows[0]) + "|")
    for row in rows[1:]:
        lines.append("| " + " | ".join(row) + " |")
    return "\n".join(lines)


def read_xlsx(path: Path) -> str:
    """One section per sheet; each sheet rendered as a Markdown table."""
    import openpyxl

    wb = openpyxl.load_workbook(filename=str(path), data_only=True, read_only=True)
    sections: list[str] = []
    for sheet_name in wb.sheetnames:
        ws = wb[sheet_name]
        rows = [
            [_cell_value(c) for c in row]
            for row in ws.iter_rows()
        ]
        if not rows:
            continue
        sections.append(f"## Sheet: {sheet_name}")
        # Treat the first row as header; if it isn't there's no harm.
        sections.append("| " + " | ".join(rows[0]) + " |")
        sections.append("|" + "|".join("---" for _ in rows[0]) + "|")
        for row in rows[1:]:
            sections.append("| " + " | ".join(row) + " |")
        sections.append("")
    return "\n".join(sections).strip()


def _cell_value(cell) -> str:
    v = cell.value
    if v is None:
        return ""
    return str(v)


def read_pdf(path: Path) -> str:
    """Extract text per page, with ``## Page N`` headings for citations."""
    import pypdf

    reader = pypdf.PdfReader(str(path))
    sections: list[str] = []
    for i, page in enumerate(reader.pages, start=1):
        text = (page.extract_text() or "").strip()
        sections.append(f"## Page {i}")
        sections.append(text or "(no extractable text on this page)")
        sections.append("")
    return "\n".join(sections).strip()


# Dispatch ------------------------------------------------------------------

_READERS = {
    "txt": read_txt,
    "csv": read_csv,
    "docx": read_docx,
    "xlsx": read_xlsx,
    "pdf": read_pdf,
}


def read(path: Path, content_type: ContentType) -> str:
    """Dispatch to the right reader based on ``content_type``."""
    if content_type not in _READERS:
        raise ValueError(f"No reader for content_type {content_type!r}")
    return _READERS[content_type](path)
