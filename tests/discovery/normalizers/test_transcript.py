"""Tests for the WebVTT transcript normalizer."""

from __future__ import annotations

import pytest

from data_platform_agents.discovery.normalizers.redaction import Redactor
from data_platform_agents.discovery.normalizers.transcript import (
    NormalizedTranscript,
    TranscriptTurn,
    VTTParseError,
    parse,
    parse_file,
)


# ----- fixtures -----------------------------------------------------------

TEAMS_TRANSCRIPT = """\
WEBVTT

00:00:00.000 --> 00:00:05.500
<v Alex Hardy>If I can spot underperforming advisers by the 5th of every month that's a win.

00:00:05.500 --> 00:00:09.200
<v Maria Barragan>And the alternative today is — what, a spreadsheet?

00:00:09.500 --> 00:00:12.000
<v Alex Hardy>Excel sent by email. Updated weekly. Sometimes.

00:00:12.500 --> 00:00:15.000
Background noise, no speaker tagged
"""

MULTILINE_CUE = """\
WEBVTT

00:00:00.000 --> 00:00:08.000
<v Lisa Chen>Confirmed — primary CRM record per client_ref.
We've been doing it that way internally for years.
"""

WITH_CUE_IDENTIFIERS = """\
WEBVTT

1
00:00:00.000 --> 00:00:03.000
<v Alex>First line.

cue-2
00:00:03.000 --> 00:00:06.000
<v Maria>Second line.
"""


# ----- parsing ------------------------------------------------------------


class TestParse:
    def test_basic_teams_transcript(self):
        t = parse(TEAMS_TRANSCRIPT, source_path="/tmp/kickoff.vtt")
        assert isinstance(t, NormalizedTranscript)
        assert t.source_path == "/tmp/kickoff.vtt"
        assert len(t.turns) == 4
        assert t.turns[0].speaker == "Alex Hardy"
        assert t.turns[0].start == "00:00:00.000"
        assert t.turns[0].end == "00:00:05.500"
        assert "underperforming advisers" in t.turns[0].text
        assert t.turns[3].speaker is None  # no <v> tag

    def test_speakers_property_ordered_and_unique(self):
        t = parse(TEAMS_TRANSCRIPT)
        assert t.speakers == ["Alex Hardy", "Maria Barragan"]

    def test_multiline_cue_joined(self):
        t = parse(MULTILINE_CUE)
        assert len(t.turns) == 1
        text = t.turns[0].text
        assert "primary CRM record" in text
        assert "doing it that way internally for years" in text

    def test_cue_identifiers_skipped(self):
        t = parse(WITH_CUE_IDENTIFIERS)
        assert len(t.turns) == 2
        assert t.turns[0].text == "First line."
        assert t.turns[1].text == "Second line."

    def test_missing_header_raises(self):
        with pytest.raises(VTTParseError, match="WEBVTT"):
            parse("00:00:00.000 --> 00:00:01.000\nText\n")

    def test_empty_after_header_returns_no_turns(self):
        t = parse("WEBVTT\n\n")
        assert t.turns == []

    def test_timestamps_without_milliseconds(self):
        t = parse("WEBVTT\n\n00:01:23 --> 00:01:25\nText.\n")
        assert len(t.turns) == 1
        assert t.turns[0].start == "00:01:23"
        assert t.turns[0].end == "00:01:25"


# ----- file IO + redaction ------------------------------------------------


class TestParseFile:
    def test_reads_file(self, tmp_path):
        p = tmp_path / "k.vtt"
        p.write_text(TEAMS_TRANSCRIPT, encoding="utf-8")
        t = parse_file(p)
        assert len(t.turns) == 4
        assert t.source_path == str(p)
        # No redaction by default
        assert t.redaction_counts == {}

    def test_redacts_when_redactor_given(self, tmp_path):
        text = (
            "WEBVTT\n\n"
            "00:00:00.000 --> 00:00:05.000\n"
            "<v Maria>Forward to maria@delivery-partner-analytics.co.uk by Friday.\n"
        )
        p = tmp_path / "k.vtt"
        p.write_text(text, encoding="utf-8")
        t = parse_file(p, redactor=Redactor())
        assert "maria@delivery-partner-analytics.co.uk" not in t.turns[0].text
        assert "[REDACTED:email]" in t.turns[0].text
        assert t.redaction_counts == {"email": 1}

    def test_redactor_counts_across_multiple_turns(self, tmp_path):
        text = (
            "WEBVTT\n\n"
            "00:00:00.000 --> 00:00:05.000\n"
            "<v A>Email a@b.com please.\n\n"
            "00:00:05.000 --> 00:00:10.000\n"
            "<v B>Also c@d.com.\n"
        )
        p = tmp_path / "k.vtt"
        p.write_text(text, encoding="utf-8")
        t = parse_file(p, redactor=Redactor())
        assert t.redaction_counts == {"email": 2}
