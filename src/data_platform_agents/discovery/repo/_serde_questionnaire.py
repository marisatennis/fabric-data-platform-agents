"""Questionnaire-response serde.

The intake questionnaire is a Markdown form with stable question IDs
(``Q1.1``, ``Q4.7``, ``Q4.7 (S-1)`` …). Clients fill it in either by typing
answers inline after each colon, or by submitting a structured response with
``answers`` already in the frontmatter. This serde supports both layouts:

  * **Frontmatter layout** — ``answers`` lives in the YAML frontmatter. Body
    is opaque prose. Preferred by the agent because it's the source of truth.
  * **Inline layout** — answers follow each ``- **Q<id>** …: <answer>`` line
    in the body. Used by clients who fill in the template directly. We
    extract those into ``answers`` on load.

If both layouts appear, the frontmatter wins (it's what subsequent agent
writes will produce). Per-source repeated blocks (``Q4.1`` under ``### Source
S-1``) are tracked: the source suffix is appended to the Q-ID so it matches
the schema's ``Q4.x (S-N)`` form.
"""

from __future__ import annotations

import re
from pathlib import Path

from ..schemas import QuestionnaireResponse
from . import frontmatter

# Matches `- **Q<id>** <question text>: <answer>` style list items.
_QID_LINE_RE = re.compile(
    r"^\s*-\s+\*\*(Q\d+\.\d+[a-z]?)\*\*\s+.*?:\s*(.*?)\s*$",
)

# Matches a `### Source S-N` heading that scopes subsequent Q4.x answers.
_SOURCE_HEADING_RE = re.compile(r"^###\s+Source\s+(S-\d+)\s*$")


def _extract_answers_from_body(body: str) -> dict[str, str]:
    """Best-effort extraction of inline ``- **Qx.y** …: <answer>`` rows.

    Empty answers (the template placeholders the client hasn't filled in) are
    omitted. Per-source blocks under ``### Source S-N`` get the ``(S-N)``
    suffix appended so the Q-ID is unique across sources.
    """
    answers: dict[str, str] = {}
    current_source: str | None = None
    for raw_line in body.splitlines():
        source_match = _SOURCE_HEADING_RE.match(raw_line)
        if source_match:
            current_source = source_match.group(1)
            continue
        m = _QID_LINE_RE.match(raw_line)
        if not m:
            continue
        qid, answer = m.group(1), m.group(2).strip()
        if not answer:
            continue
        if current_source and qid.startswith("Q4."):
            qid = f"{qid} ({current_source})"
        answers[qid] = answer
    return answers


def loads(text: str) -> tuple[QuestionnaireResponse, str]:
    """Parse a questionnaire response into ``(model, body)``.

    If the frontmatter already has ``answers``, that's used as-is. Otherwise
    we extract answers from the body — supports clients who type directly
    into the Markdown template.
    """
    fm, body = frontmatter.split(text)
    if "answers" not in fm or not fm.get("answers"):
        fm["answers"] = _extract_answers_from_body(body)
    response = QuestionnaireResponse.model_validate(fm)
    return response, body


def dumps(response: QuestionnaireResponse, body: str = "") -> str:
    """Serialise the response. Answers always live in the frontmatter on output."""
    fm = response.model_dump(mode="json", exclude_none=True)
    return frontmatter.join(fm, body)


def load_file(path: Path) -> tuple[QuestionnaireResponse, str]:
    return loads(path.read_text(encoding="utf-8"))


def dump_file(path: Path, response: QuestionnaireResponse, body: str = "") -> None:
    path.write_text(dumps(response, body), encoding="utf-8")
