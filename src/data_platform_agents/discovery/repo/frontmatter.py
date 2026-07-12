"""YAML frontmatter split/join.

All four engagement artifacts are Markdown files that begin with a YAML
frontmatter block delimited by '---' on its own line. This module gives the
serdes one canonical place to split that off and stitch it back on, so each
serde can focus on the body.

Round-trip property: ``join(*split(text)) == text`` whenever ``text`` has a
valid frontmatter block (modulo trailing-newline normalisation).
"""

from __future__ import annotations

import re
from typing import Any

import yaml

_FRONTMATTER_RE = re.compile(
    r"\A---\s*\n(?P<yaml>.*?)\n---\s*(?:\n|\Z)",
    re.DOTALL,
)


class FrontmatterError(ValueError):
    """Raised when a file is expected to have YAML frontmatter and doesn't."""


def split(text: str) -> tuple[dict[str, Any], str]:
    """Split a Markdown document into (frontmatter dict, body string).

    Raises FrontmatterError if no frontmatter block is found.
    """
    match = _FRONTMATTER_RE.match(text)
    if not match:
        raise FrontmatterError(
            "Document does not start with a YAML frontmatter block (---\\n...\\n---)"
        )
    yaml_text = match.group("yaml")
    body = text[match.end() :]
    data = yaml.safe_load(yaml_text)
    if data is None:
        data = {}
    if not isinstance(data, dict):
        raise FrontmatterError(
            f"Frontmatter must be a YAML mapping; got {type(data).__name__}"
        )
    return data, body


def join(frontmatter: dict[str, Any], body: str) -> str:
    """Compose a Markdown document from a frontmatter dict and body.

    Emits the frontmatter with ``yaml.safe_dump`` (sort_keys=False so the
    caller controls key order) and ensures exactly one blank line between
    the closing '---' and the body.
    """
    yaml_text = yaml.safe_dump(
        frontmatter,
        sort_keys=False,
        default_flow_style=False,
        allow_unicode=True,
    )
    # yaml.safe_dump always ends with a newline; trim it so our framing is exact.
    yaml_text = yaml_text.rstrip("\n")
    return f"---\n{yaml_text}\n---\n\n{body.lstrip(chr(10))}"
