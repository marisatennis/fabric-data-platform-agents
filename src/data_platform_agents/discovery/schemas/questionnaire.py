"""Questionnaire-response schema.

Mirrors templates/engagement/00-intake/questionnaire-template.md. The
questionnaire is deliberately mostly free-text — most answers are prose the
client writes during scoping. The schema captures the structured envelope
(submission metadata, attachments) and stores the answers as a dict keyed by
question ID (Q1.1, Q4.x (S-1), etc.) so the extraction agent can look up an
answer by its stable ID without re-parsing.
"""

from __future__ import annotations

from datetime import date
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

# Loose regex for the question-id format used in the template. Permits the
# parenthesised suffix for source-system-specific questions like 'Q4.7 (S-1)'.
_QID_RE = r"^Q\d+\.\d+[a-z]?( \(S-\d+\))?$"


class QuestionnaireResponse(BaseModel):
    """A filled-in intake questionnaire.

    The `answers` dict maps a question ID to the client's response. Values
    are kept as flexible JSON-able types (str | int | bool | float | list |
    dict) because some questions ask for nested structures (e.g. per-source
    blocks under §4 use repeated blocks Q4.1..Q4.10 that the agent flattens
    into per-source dicts).
    """

    model_config = ConfigDict(extra="ignore", str_strip_whitespace=True)

    template_version: str
    template_type: Literal["client-intake-questionnaire"]

    submitted_by: str = Field(min_length=1)
    submitted_on: date

    answers: dict[str, str | int | bool | float | list | dict | None] = Field(
        default_factory=dict
    )

    attachments: list[str] = Field(
        default_factory=list,
        description="SharePoint URLs to supplementary docs (sample data, prior architecture, reports)",
    )

    @field_validator("answers")
    @classmethod
    def _check_question_ids(cls, value: dict[str, object]) -> dict[str, object]:
        import re

        bad = [k for k in value if not re.match(_QID_RE, k)]
        if bad:
            raise ValueError(
                f"Invalid question IDs (expected Q<section>.<num>[<letter>][ (S-<n>)]): {bad}"
            )
        return value

    def answer(self, question_id: str) -> object:
        """Convenience accessor for a specific question's answer."""
        return self.answers.get(question_id)
