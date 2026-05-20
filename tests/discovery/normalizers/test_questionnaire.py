"""Tests for the questionnaire normalizer."""

from __future__ import annotations

import pytest

from data_platform_agents.discovery.normalizers.questionnaire import parse, parse_file
from data_platform_agents.discovery.normalizers.redaction import Redactor


INLINE_FILLED = """\
---
template_version: '0.1'
template_type: client-intake-questionnaire
submitted_by: Jane Smith
submitted_on: 2026-05-15
---

# Intake

## 1. Engagement context

- **Q1.1** Engagement sponsor: Jane Smith, CEO, jane@acme.com
- **Q1.5** Named technical approver: Tom Wright, CTO, tom@acme.com — call him on +44 7700 900111
"""


class TestParse:
    def test_extracts_inline_answers(self):
        r = parse(INLINE_FILLED)
        assert r.answers["Q1.1"] == "Jane Smith, CEO, jane@acme.com"
        assert "Tom Wright, CTO" in r.answers["Q1.5"]

    def test_redactor_redacts_string_answers(self):
        r = parse(INLINE_FILLED, redactor=Redactor())
        assert "jane@acme.com" not in r.answers["Q1.1"]
        assert "[REDACTED:email]" in r.answers["Q1.1"]
        # Phone in Q1.5 also redacted
        assert "+44 7700 900111" not in r.answers["Q1.5"]
        # The role names + commas survive — redaction only hits the patterns
        assert "Jane Smith, CEO" in r.answers["Q1.1"]

    def test_non_string_answers_left_alone(self):
        # Note: 'Q4.1' alone (no source suffix) doesn't satisfy the source rule,
        # so we use a top-level Q-ID here.
        text = (
            "---\n"
            "template_version: '0.1'\n"
            "template_type: client-intake-questionnaire\n"
            "submitted_by: Jane\n"
            "submitted_on: 2026-05-15\n"
            "answers:\n"
            "  Q4.7 (S-1):\n"
            "    refresh: nightly\n"
            "    volume_gb: 200\n"
            "    contact: ops@acme.com\n"
            "---\n"
        )
        r = parse(text, redactor=Redactor())
        # Nested dict answer left as-is (per the docstring rationale)
        nested = r.answers["Q4.7 (S-1)"]
        assert isinstance(nested, dict)
        assert nested["refresh"] == "nightly"
        assert nested["contact"] == "ops@acme.com"  # NOT redacted


class TestParseFile:
    def test_reads_file_and_returns_counts(self, tmp_path):
        p = tmp_path / "kickoff.md"
        p.write_text(INLINE_FILLED, encoding="utf-8")
        r, counts = parse_file(p)
        assert r.answers["Q1.1"].startswith("Jane Smith")
        assert counts == {}

    def test_redactor_returns_aggregate_counts(self, tmp_path):
        p = tmp_path / "kickoff.md"
        p.write_text(INLINE_FILLED, encoding="utf-8")
        _r, counts = parse_file(p, redactor=Redactor())
        # 2 emails (Q1.1 + Q1.5) and 1 phone (Q1.5)
        assert counts.get("email", 0) >= 2
        assert counts.get("uk_phone", 0) >= 1
