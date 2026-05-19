"""RFC-5322 .eml normalizer.

Uses the standard-library :mod:`email` module with the modern policy. Output
is :class:`NormalizedEmail` — what the extractor and approval-capture
sub-agents consume.

We do not parse .msg (Outlook proprietary). Consultants forwarding emails as
attachments save them as .eml from Outlook ("Save as → .eml") or the agent
ingests them via Graph (which returns RFC-822 MIME). If we encounter .msg
files in production, a separate ticket will add ``extract-msg`` as a
preprocessing step — out of scope here.
"""

from __future__ import annotations

import email
from email.message import EmailMessage
from email.policy import default as default_policy
from email.utils import getaddresses, parsedate_to_datetime
from datetime import datetime
from pathlib import Path

from pydantic import BaseModel, ConfigDict, Field

from .redaction import Redactor


class EmailParseError(ValueError):
    """A .eml file was missing a header we treat as required (Message-ID,
    From, Date) or had a malformed Date."""


class NormalizedEmail(BaseModel):
    """A parsed email, ready for downstream sub-agents.

    ``message_id`` is the canonical identifier — used as the citation key for
    EmailCitation in the schemas. Body is normalised to plain text;
    ``body_html`` is preserved when present so the agent can fall back to it
    if the plain part is empty / boilerplate.
    """

    model_config = ConfigDict(extra="ignore", str_strip_whitespace=True)

    message_id: str = Field(min_length=1)
    from_address: str = Field(min_length=1)
    to_addresses: list[str] = Field(default_factory=list)
    cc_addresses: list[str] = Field(default_factory=list)
    subject: str | None = None
    sent_at: datetime
    body_text: str = ""
    body_html: str | None = None
    attachments: list[str] = Field(default_factory=list)
    redaction_counts: dict[str, int] = Field(default_factory=dict)


def _addresses(header_value: str | None) -> list[str]:
    if not header_value:
        return []
    return [addr for _name, addr in getaddresses([header_value]) if addr]


def _first_address(header_value: str | None) -> str:
    addrs = _addresses(header_value)
    if not addrs:
        raise EmailParseError("Missing or unparsable From: address")
    return addrs[0]


def _get_body(msg: EmailMessage) -> tuple[str, str | None]:
    """Return ``(plain, html_or_None)`` extracted from the message.

    Uses ``get_body(preferencelist=...)`` for both, then falls back to walking
    the parts when the message isn't structured the way that helper expects.
    """
    plain_part = msg.get_body(preferencelist=("plain",))
    html_part = msg.get_body(preferencelist=("html",))
    plain = ""
    html: str | None = None
    if plain_part is not None:
        plain = plain_part.get_content().strip()
    if html_part is not None:
        html = html_part.get_content().strip() or None

    # Fallback: a malformed single-part message may not match get_body.
    if not plain and not html and msg.get_content_maintype() == "text":
        plain = msg.get_content().strip()

    return plain, html


def _attachments(msg: EmailMessage) -> list[str]:
    names: list[str] = []
    for part in msg.iter_attachments():
        name = part.get_filename()
        if name:
            names.append(name)
    return names


def parse(raw_bytes: bytes) -> NormalizedEmail:
    """Parse raw .eml bytes into :class:`NormalizedEmail`."""
    msg = email.message_from_bytes(raw_bytes, policy=default_policy)
    if not isinstance(msg, EmailMessage):  # pragma: no cover — defensive
        raise EmailParseError("Parser did not return an EmailMessage")

    message_id = (msg.get("Message-ID") or "").strip()
    if not message_id:
        raise EmailParseError("Missing Message-ID header")

    date_header = msg.get("Date")
    if not date_header:
        raise EmailParseError("Missing Date header")
    try:
        sent_at = parsedate_to_datetime(date_header)
    except (TypeError, ValueError) as e:
        raise EmailParseError(f"Bad Date header: {date_header!r} — {e}") from e

    plain, html = _get_body(msg)

    return NormalizedEmail(
        message_id=message_id,
        from_address=_first_address(msg.get("From")),
        to_addresses=_addresses(msg.get("To")),
        cc_addresses=_addresses(msg.get("Cc")),
        subject=msg.get("Subject"),
        sent_at=sent_at,
        body_text=plain,
        body_html=html,
        attachments=_attachments(msg),
    )


def parse_file(
    path: Path,
    *,
    redactor: Redactor | None = None,
) -> NormalizedEmail:
    """Parse a .eml file. If ``redactor`` is given, the body text (and HTML,
    when present) is redacted; the count is recorded on the result."""
    em = parse(Path(path).read_bytes())
    if redactor is None:
        return em

    plain_red, plain_counts = redactor.redact(em.body_text)
    html_red: str | None = None
    html_counts: dict[str, int] = {}
    if em.body_html:
        html_red, html_counts = redactor.redact(em.body_html)
    combined: dict[str, int] = {}
    for k, v in plain_counts.items():
        combined[k] = combined.get(k, 0) + v
    for k, v in html_counts.items():
        combined[k] = combined.get(k, 0) + v
    return em.model_copy(
        update={
            "body_text": plain_red,
            "body_html": html_red,
            "redaction_counts": combined,
        }
    )
