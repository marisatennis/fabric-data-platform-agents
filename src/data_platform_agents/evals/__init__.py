"""Golden-eval harness — diff agent output against golden references (#55693).

Runs the agents against a known-good engagement fixture and diffs the result
against the golden reference, so a bad output (a dropped source, a wrong grain,
a broken FK) is caught — the guardrail for when the agents use LLM judgement.
"""

from __future__ import annotations

from .catalog_diff import (
    CatalogDiff,
    ItemDiff,
    SectionDiff,
    diff_catalogs,
    render_diff,
)

__all__ = [
    "ItemDiff",
    "SectionDiff",
    "CatalogDiff",
    "diff_catalogs",
    "render_diff",
]
