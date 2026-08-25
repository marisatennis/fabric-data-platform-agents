"""Tests for the PII redactor."""

from __future__ import annotations

import re

from data_platform_agents.discovery.normalizers.redaction import Redactor, redact


class TestDefaultRules:
    def test_email_redacted(self):
        out, counts = Redactor().redact("Please reply to alice.smith@delivery-partner.com today.")
        assert "alice.smith@delivery-partner.com" not in out
        assert "[REDACTED:email]" in out
        assert counts["email"] == 1

    def test_uk_phone_with_country_code(self):
        out, counts = Redactor().redact("Call us on +44 20 7946 0958 any time.")
        assert "+44" not in out
        assert counts.get("uk_phone", 0) == 1

    def test_uk_mobile(self):
        out, counts = Redactor().redact("My mobile is 07700 900123, thanks.")
        assert "07700 900123" not in out
        assert counts.get("uk_phone", 0) == 1

    def test_no_pii_returns_empty_counts(self):
        out, counts = Redactor().redact("Nothing sensitive here.")
        assert out == "Nothing sensitive here."
        assert counts == {}

    def test_multiple_matches_counted(self):
        out, counts = Redactor().redact("Email a@b.com or c@d.com, or both.")
        assert counts["email"] == 2
        assert "a@b.com" not in out
        assert "c@d.com" not in out


class TestCustomRules:
    def test_caller_can_override_rules(self):
        rules = [("project_code", re.compile(r"PROJ-\d{4}"))]
        out, counts = Redactor(rules=rules).redact("See PROJ-1234 and PROJ-5678.")
        assert "PROJ-1234" not in out
        assert counts["project_code"] == 2

    def test_custom_placeholder(self):
        out, _ = Redactor(placeholder="<<{label}>>").redact("Email a@b.com")
        assert "<<email>>" in out

    def test_no_rules_means_no_redaction(self):
        out, counts = Redactor(rules=[]).redact("a@b.com 07700 900123")
        assert out == "a@b.com 07700 900123"
        assert counts == {}


class TestCallable:
    def test_module_level_convenience(self):
        out = redact("Contact a@b.com")
        assert "a@b.com" not in out

    def test_redactor_callable_returns_text_only(self):
        r = Redactor()
        result = r("Contact a@b.com")
        assert isinstance(result, str)
        assert "a@b.com" not in result
