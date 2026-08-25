"""Tests for the .eml normalizer."""

from __future__ import annotations

from datetime import datetime, timezone

import pytest

from data_platform_agents.discovery.normalizers.email import (
    EmailParseError,
    NormalizedEmail,
    parse,
    parse_file,
)
from data_platform_agents.discovery.normalizers.redaction import Redactor


# ----- fixtures -----------------------------------------------------------

SIMPLE_EML = b"""\
From: Lisa Chen <lisa@meridian.test>
To: Maria Barragan <maria@delivery-partner.com>
Cc: Alex Hardy <alex@meridian.test>, Raj Patel <raj@meridian.test>
Subject: Re: client dedupe rule for the engagement
Date: Tue, 19 May 2026 14:30:00 +0000
Message-ID: <CAGxYz-meridian-001@mail.meridian.test>
Content-Type: text/plain; charset="utf-8"

Confirmed - primary CRM record per client_ref.
We have been doing it that way internally for years.

Lisa
"""

MULTIPART_EML = b"""\
From: Lisa Chen <lisa@meridian.test>
To: maria@delivery-partner.com
Subject: Multipart
Date: Tue, 19 May 2026 15:00:00 +0000
Message-ID: <multi-001@meridian.test>
MIME-Version: 1.0
Content-Type: multipart/alternative; boundary="BOUNDARY"

--BOUNDARY
Content-Type: text/plain; charset="utf-8"

Plain text body here.

--BOUNDARY
Content-Type: text/html; charset="utf-8"

<html><body><p>HTML body here.</p></body></html>

--BOUNDARY--
"""

WITH_ATTACHMENT_EML = b"""\
From: Alex <alex@meridian.test>
To: maria@delivery-partner.com
Subject: Attached
Date: Tue, 19 May 2026 16:00:00 +0000
Message-ID: <attach-001@meridian.test>
MIME-Version: 1.0
Content-Type: multipart/mixed; boundary="BOUNDARY"

--BOUNDARY
Content-Type: text/plain; charset="utf-8"

See attached.

--BOUNDARY
Content-Type: application/pdf; name="contract.pdf"
Content-Disposition: attachment; filename="contract.pdf"
Content-Transfer-Encoding: base64

VGhpcyBpcyBub3QgcmVhbCBQREYgY29udGVudC4=

--BOUNDARY--
"""


# ----- parse --------------------------------------------------------------


class TestParse:
    def test_simple_email_fields(self):
        em = parse(SIMPLE_EML)
        assert em.message_id == "<CAGxYz-meridian-001@mail.meridian.test>"
        assert em.from_address == "lisa@meridian.test"
        assert em.to_addresses == ["maria@delivery-partner.com"]
        assert em.cc_addresses == ["alex@meridian.test", "raj@meridian.test"]
        assert em.subject == "Re: client dedupe rule for the engagement"
        assert em.sent_at == datetime(2026, 5, 19, 14, 30, tzinfo=timezone.utc)
        assert "primary CRM record per client_ref" in em.body_text
        assert em.body_html is None
        assert em.attachments == []

    def test_multipart_extracts_plain_and_html(self):
        em = parse(MULTIPART_EML)
        assert "Plain text body here" in em.body_text
        assert em.body_html is not None
        assert "<p>HTML body here.</p>" in em.body_html

    def test_attachment_filenames_listed(self):
        em = parse(WITH_ATTACHMENT_EML)
        assert em.attachments == ["contract.pdf"]
        # Body still parses
        assert "See attached" in em.body_text

    def test_missing_message_id_raises(self):
        bad = SIMPLE_EML.replace(b"Message-ID: <CAGxYz-meridian-001@mail.meridian.test>\n", b"")
        with pytest.raises(EmailParseError, match="Message-ID"):
            parse(bad)

    def test_missing_date_raises(self):
        bad = SIMPLE_EML.replace(b"Date: Tue, 19 May 2026 14:30:00 +0000\n", b"")
        with pytest.raises(EmailParseError, match="Date"):
            parse(bad)

    def test_missing_from_raises(self):
        bad = SIMPLE_EML.replace(b"From: Lisa Chen <lisa@meridian.test>\n", b"")
        with pytest.raises(EmailParseError, match="From"):
            parse(bad)


# ----- parse_file + redaction --------------------------------------------


class TestParseFile:
    def test_reads_file(self, tmp_path):
        p = tmp_path / "msg.eml"
        p.write_bytes(SIMPLE_EML)
        em = parse_file(p)
        assert em.from_address == "lisa@meridian.test"
        assert em.redaction_counts == {}

    def test_redactor_redacts_body(self, tmp_path):
        text = (
            b"From: a@b.com\n"
            b"To: c@d.com\n"
            b"Subject: x\n"
            b"Date: Tue, 19 May 2026 14:00:00 +0000\n"
            b"Message-ID: <redact-001@x.com>\n"
            b"Content-Type: text/plain\n\n"
            b"Forward to alex@meridian.test before 17:00.\n"
        )
        p = tmp_path / "r.eml"
        p.write_bytes(text)
        em = parse_file(p, redactor=Redactor())
        assert "alex@meridian.test" not in em.body_text
        # body_text was the only place an email lived (headers aren't redacted)
        assert em.redaction_counts == {"email": 1}

    def test_headers_not_redacted(self, tmp_path):
        """from/to/cc come from headers — those stay intact even with the
        redactor on. Otherwise the agent can't act on approval evidence."""
        p = tmp_path / "msg.eml"
        p.write_bytes(SIMPLE_EML)
        em = parse_file(p, redactor=Redactor())
        assert em.from_address == "lisa@meridian.test"
        assert "maria@delivery-partner.com" in em.to_addresses
