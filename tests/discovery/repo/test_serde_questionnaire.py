"""Tests for the questionnaire-response serde."""

from __future__ import annotations

from datetime import date

import pytest
from pydantic import ValidationError

from data_platform_agents.discovery.repo import _serde_questionnaire as serde
from data_platform_agents.discovery.schemas import QuestionnaireResponse


# A response in the FRONTMATTER layout (answers in YAML).
FRONTMATTER_LAYOUT = """\
---
template_version: '0.1'
template_type: client-intake-questionnaire
submitted_by: Jane Smith
submitted_on: 2026-05-15
answers:
  Q1.1: Jane Smith, CEO, jane@acme.com
  Q1.5: Jane Smith (technical)
  Q2.3a: Adviser performance vs target
attachments: []
---

# Filled-in questionnaire — Acme

(body intentionally minimal)
"""

# A response in the INLINE layout (client filled out the template directly).
INLINE_LAYOUT = """\
---
template_version: '0.1'
template_type: client-intake-questionnaire
submitted_by: Jane Smith
submitted_on: 2026-05-15
---

# Client Intake Questionnaire

## 1. Engagement context

- **Q1.1** Engagement sponsor (named decision-maker, role, email): Jane Smith, CEO, jane@acme.com
- **Q1.2** Other key stakeholders (name, role, "wants to see…"): John Doe, COO, monthly KPIs
- **Q1.5** Named technical approver for design decisions:
- **Q1.8** For each business area expected to be in scope ...:
    - Area: Sales       Contact: Jane Smith, Head of Sales, jane@acme.com

## 4. Source systems

### Source S-1

- **Q4.1** Name and vendor: Salesforce CRM (Salesforce Inc.)
- **Q4.2** Business owner: Jane Smith, Head of Sales

### Source S-2

- **Q4.1** Name and vendor: Oracle ledger (Oracle)
"""


class TestFrontmatterLayout:
    def test_answers_from_frontmatter(self):
        r, body = serde.loads(FRONTMATTER_LAYOUT)
        assert r.answers["Q1.1"] == "Jane Smith, CEO, jane@acme.com"
        assert r.answers["Q2.3a"] == "Adviser performance vs target"
        assert "(body intentionally minimal)" in body

    def test_roundtrip(self):
        r, body = serde.loads(FRONTMATTER_LAYOUT)
        text = serde.dumps(r, body)
        r2, _ = serde.loads(text)
        assert r2 == r


class TestInlineLayout:
    def test_answers_extracted_from_body(self):
        r, _ = serde.loads(INLINE_LAYOUT)
        # Filled answers present
        assert r.answers["Q1.1"] == "Jane Smith, CEO, jane@acme.com"
        assert r.answers["Q1.2"] == "John Doe, COO, monthly KPIs"
        # Unfilled answer (Q1.5 has nothing after the colon) → omitted
        assert "Q1.5" not in r.answers

    def test_source_suffix_added(self):
        r, _ = serde.loads(INLINE_LAYOUT)
        assert r.answers["Q4.1 (S-1)"] == "Salesforce CRM (Salesforce Inc.)"
        assert r.answers["Q4.2 (S-1)"] == "Jane Smith, Head of Sales"
        assert r.answers["Q4.1 (S-2)"] == "Oracle ledger (Oracle)"

    def test_dump_writes_answers_into_frontmatter(self):
        r, body = serde.loads(INLINE_LAYOUT)
        text = serde.dumps(r, body)
        # Answers must end up in the YAML frontmatter, not the body
        assert "answers:" in text.split("---\n", 2)[1]


class TestValidation:
    def test_invalid_qid_in_frontmatter_raises(self):
        bad = (
            "---\n"
            "template_version: '0.1'\n"
            "template_type: client-intake-questionnaire\n"
            "submitted_by: Jane\n"
            "submitted_on: 2026-05-15\n"
            "answers:\n"
            "  not-a-qid: value\n"
            "---\n"
        )
        with pytest.raises(ValidationError, match="Invalid question IDs"):
            serde.loads(bad)


class TestFileIO:
    def test_file_roundtrip(self, tmp_path):
        path = tmp_path / "kickoff.md"
        r = QuestionnaireResponse(
            template_version="0.1",
            template_type="client-intake-questionnaire",
            submitted_by="Jane",
            submitted_on=date(2026, 5, 15),
            answers={"Q1.1": "Jane Smith"},
        )
        serde.dump_file(path, r, body="# Header\n")
        r2, body = serde.load_file(path)
        assert r2.answers == r.answers
        assert "# Header" in body
