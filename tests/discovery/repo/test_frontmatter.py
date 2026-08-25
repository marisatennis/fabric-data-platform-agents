"""Tests for frontmatter split/join."""

from __future__ import annotations

import pytest

from data_platform_agents.discovery.repo import frontmatter


class TestSplit:
    def test_simple_frontmatter(self):
        text = "---\ntitle: Hello\nphase: use_case\n---\n\n# Body\n"
        fm, body = frontmatter.split(text)
        assert fm == {"title": "Hello", "phase": "use_case"}
        assert body == "# Body\n"

    def test_no_blank_line_after_frontmatter(self):
        text = "---\ntitle: Hello\n---\nbody\n"
        fm, body = frontmatter.split(text)
        assert fm == {"title": "Hello"}
        assert body == "body\n"

    def test_empty_frontmatter(self):
        text = "---\n\n---\nbody\n"
        fm, body = frontmatter.split(text)
        assert fm == {}
        assert body == "body\n"

    def test_no_frontmatter_raises(self):
        with pytest.raises(frontmatter.FrontmatterError):
            frontmatter.split("# Just a body\n")

    def test_non_mapping_frontmatter_raises(self):
        with pytest.raises(frontmatter.FrontmatterError, match="must be a YAML mapping"):
            frontmatter.split("---\n- a\n- b\n---\nbody")

    def test_nested_frontmatter(self):
        text = "---\nengagement:\n  client: Acme\n  project: dp\nphase: use_case\n---\n\nbody"
        fm, body = frontmatter.split(text)
        assert fm["engagement"]["client"] == "Acme"
        assert fm["phase"] == "use_case"


class TestJoin:
    def test_basic_roundtrip(self):
        original = "---\ntitle: Hello\nphase: use_case\n---\n\n# Body\n"
        fm, body = frontmatter.split(original)
        rebuilt = frontmatter.join(fm, body)
        assert rebuilt == original

    def test_preserves_key_order(self):
        fm = {"zebra": 1, "alpha": 2, "midpoint": 3}
        out = frontmatter.join(fm, "body\n")
        # zebra must appear before alpha in the emitted YAML
        zebra_idx = out.index("zebra:")
        alpha_idx = out.index("alpha:")
        assert zebra_idx < alpha_idx

    def test_blank_line_between_frontmatter_and_body(self):
        out = frontmatter.join({"a": 1}, "Body line\n")
        assert "---\n\nBody line" in out

    def test_nested_dict_roundtrip(self):
        fm = {
            "engagement": {"client": "Acme", "project": "dp", "start_date": "2026-05-15"},
            "phase": "use_case",
            "tags": ["a", "b"],
        }
        out = frontmatter.join(fm, "body\n")
        fm2, _ = frontmatter.split(out)
        assert fm2 == fm
