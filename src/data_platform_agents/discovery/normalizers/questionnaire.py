"""Questionnaire-response normalizer.

The structural parsing already lives in :mod:`..repo._serde_questionnaire`
(supports both frontmatter-layout and inline-layout responses). This module
is a thin wrapper that adds the optional redaction pass and exposes a
``parse_file`` signature consistent with the transcript and email
normalizers.
"""

from __future__ import annotations

from pathlib import Path

from ..repo._serde_questionnaire import load_file as _load
from ..repo._serde_questionnaire import loads as _loads
from ..schemas import QuestionnaireResponse
from .redaction import Redactor


def _redact_answers(
    response: QuestionnaireResponse, redactor: Redactor
) -> tuple[QuestionnaireResponse, dict[str, int]]:
    total: dict[str, int] = {}
    new_answers: dict[str, object] = {}
    for qid, value in response.answers.items():
        if isinstance(value, str):
            redacted, counts = redactor.redact(value)
            for k, v in counts.items():
                total[k] = total.get(k, 0) + v
            new_answers[qid] = redacted
        else:
            # Non-string answers (dicts, lists, ints, bool) — leave alone.
            # Real questionnaires keep nested structures unredacted; the LLM
            # gets enough context from the string fields where PII typically
            # lives.
            new_answers[qid] = value
    return (
        response.model_copy(update={"answers": new_answers}),
        total,
    )


def parse(text: str, *, redactor: Redactor | None = None) -> QuestionnaireResponse:
    """Parse a questionnaire response from raw Markdown text."""
    response, _body = _loads(text)
    if redactor is None:
        return response
    response, _ = _redact_answers(response, redactor)
    return response


def parse_file(
    path: Path,
    *,
    redactor: Redactor | None = None,
) -> tuple[QuestionnaireResponse, dict[str, int]]:
    """Parse a questionnaire-response .md file.

    Returns ``(response, redaction_counts)`` — the counts are returned
    separately (unlike transcript/email which carry them on the result)
    because :class:`QuestionnaireResponse` already exists as a catalog-side
    schema and we don't want to bolt a stats field onto it.
    """
    response, _body = _load(Path(path))
    if redactor is None:
        return response, {}
    return _redact_answers(response, redactor)
