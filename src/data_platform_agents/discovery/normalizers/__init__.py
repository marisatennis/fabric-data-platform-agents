"""Normalizers — raw artifacts → structured input for the sub-agents.

Three pure-parsing modules; no LLM. Each accepts a file path (or in-memory
text/bytes) plus an optional :class:`Redactor` and returns a typed model the
extractor / contradiction finder / approval-capture sub-agents consume.

  - :mod:`.transcript` — WebVTT (.vtt) → :class:`NormalizedTranscript`
  - :mod:`.email` — RFC-5322 .eml → :class:`NormalizedEmail`
  - :mod:`.questionnaire` — questionnaire .md → :class:`QuestionnaireResponse`

ADO #55681. Used downstream by #55682 (extractor), #55685 (contradiction
finder), #55688 (approval capture).
"""

from __future__ import annotations

from . import email, questionnaire, transcript
from .email import EmailParseError, NormalizedEmail
from .redaction import DEFAULT_EMAIL_RE, DEFAULT_UK_PHONE_RE, Redactor, redact
from .transcript import (
    NormalizedTranscript,
    TranscriptTurn,
    VTTParseError,
)

__all__ = [
    "DEFAULT_EMAIL_RE",
    "DEFAULT_UK_PHONE_RE",
    "EmailParseError",
    "NormalizedEmail",
    "NormalizedTranscript",
    "Redactor",
    "TranscriptTurn",
    "VTTParseError",
    "email",
    "questionnaire",
    "redact",
    "transcript",
]
