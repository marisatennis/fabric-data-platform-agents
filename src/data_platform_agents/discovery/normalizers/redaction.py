"""Configurable PII redaction.

A normalizer can optionally pass extracted text through :class:`Redactor`
before handing it to a sub-agent. The default rules cover email addresses
and UK-formatted phone numbers — enough to keep the LLM call from seeing
incidental contact details in transcripts and emails. Custom patterns are
added by the caller; nothing is hard-coded that can't be turned off.

Redaction does NOT run by default — agents that need the raw text (e.g.
the approval-capture sub-agent reading a verbatim email quote) get it
unredacted. Agents that don't need PII (e.g. the contradiction finder
reasoning over content) get it redacted.
"""

from __future__ import annotations

import re
from collections.abc import Iterable

# Loose patterns — over-redact rather than miss. The LLM doesn't need exact
# email/phone strings; if the redactor over-fires the agent just sees more
# tokens.
DEFAULT_EMAIL_RE = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")

# Matches UK landline & mobile in any of the common written forms:
#   +44 7700 900123, 07700 900123, (020) 7946 0958, +44-20-7946-0958
DEFAULT_UK_PHONE_RE = re.compile(
    r"(?:\+44|0044|\(0\)|0)\s*(?:\d[\d\s\-()]{7,})\d",
)


class Redactor:
    """Replaces regex matches with a placeholder.

    Built so the calling agent can record *what was redacted* (count, kinds)
    in its run metadata — :meth:`redact` returns ``(redacted_text, counts)``
    where ``counts`` maps each rule label to the number of matches replaced.
    """

    def __init__(
        self,
        rules: Iterable[tuple[str, re.Pattern[str]]] | None = None,
        placeholder: str = "[REDACTED:{label}]",
    ) -> None:
        if rules is None:
            rules = [
                ("email", DEFAULT_EMAIL_RE),
                ("uk_phone", DEFAULT_UK_PHONE_RE),
            ]
        self._rules: list[tuple[str, re.Pattern[str]]] = list(rules)
        self._placeholder = placeholder

    def redact(self, text: str) -> tuple[str, dict[str, int]]:
        counts: dict[str, int] = {}
        out = text
        for label, pattern in self._rules:
            replacement = self._placeholder.format(label=label)
            out, n = pattern.subn(replacement, out)
            if n:
                counts[label] = counts.get(label, 0) + n
        return out, counts

    def __call__(self, text: str) -> str:
        """Convenience: redact and return only the text."""
        return self.redact(text)[0]


def redact(text: str) -> str:
    """Module-level convenience using the default rules."""
    return Redactor()(text)
