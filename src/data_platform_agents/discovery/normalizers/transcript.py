"""WebVTT transcript normalizer.

Teams exports meeting transcripts as ``.vtt`` files. The relevant bits per
cue look like::

    00:01:23.450 --> 00:01:28.100
    <v Alex Hardy>If I can spot underperforming advisers by month-end…

The ``<v Speaker>`` tag is the Teams convention for attributing a cue to a
participant; cues without it (rare in Teams output) get ``speaker=None``.

Output: :class:`NormalizedTranscript` carrying a list of :class:`TranscriptTurn`.
That's what the extractor sub-agent and contradiction finder consume.
"""

from __future__ import annotations

import re
from pathlib import Path

from pydantic import BaseModel, ConfigDict, Field

from .redaction import Redactor

# Timestamp range:  HH:MM:SS.fff --> HH:MM:SS.fff
_TIMESTAMP_RE = re.compile(
    r"^(?P<start>\d{2}:\d{2}:\d{2}(?:\.\d{3})?)"
    r"\s+-->\s+"
    r"(?P<end>\d{2}:\d{2}:\d{2}(?:\.\d{3})?)"
    r"(?:\s+.*)?$"  # ignore alignment / settings after the timestamp
)

# <v Speaker Name>text  or  <v Speaker Name>text</v>
_SPEAKER_TAG_RE = re.compile(r"^<v\s+([^>]+?)>(.*?)(?:</v>)?$", re.DOTALL)


class TranscriptTurn(BaseModel):
    """One cue from a WebVTT file.

    ``speaker`` is ``None`` when the cue had no ``<v …>`` attribution.
    ``text`` is the cue body with the speaker tag stripped; multi-line cues
    are joined with single spaces.
    """

    model_config = ConfigDict(extra="ignore", str_strip_whitespace=True)

    speaker: str | None = None
    start: str = Field(min_length=8, description="HH:MM:SS[.fff]")
    end: str = Field(min_length=8, description="HH:MM:SS[.fff]")
    text: str = Field(min_length=1)


class NormalizedTranscript(BaseModel):
    """A parsed transcript ready for downstream sub-agents."""

    model_config = ConfigDict(extra="ignore", str_strip_whitespace=True)

    source_path: str
    turns: list[TranscriptTurn] = Field(default_factory=list)
    redaction_counts: dict[str, int] = Field(default_factory=dict)

    @property
    def speakers(self) -> list[str]:
        seen: set[str] = set()
        ordered: list[str] = []
        for t in self.turns:
            if t.speaker and t.speaker not in seen:
                seen.add(t.speaker)
                ordered.append(t.speaker)
        return ordered


class VTTParseError(ValueError):
    """The .vtt file didn't start with 'WEBVTT' or was otherwise malformed."""


def _parse_cue(timestamp_line: str, text_lines: list[str]) -> TranscriptTurn:
    ts = _TIMESTAMP_RE.match(timestamp_line)
    if not ts:
        raise VTTParseError(f"Bad timestamp line: {timestamp_line!r}")
    text = " ".join(line.strip() for line in text_lines if line.strip())
    speaker: str | None = None
    m = _SPEAKER_TAG_RE.match(text)
    if m:
        speaker = m.group(1).strip()
        text = m.group(2).strip()
    return TranscriptTurn(
        speaker=speaker,
        start=ts.group("start"),
        end=ts.group("end"),
        text=text,
    )


def parse(text: str, *, source_path: str = "<inline>") -> NormalizedTranscript:
    """Parse a WebVTT document into :class:`NormalizedTranscript`."""
    lines = text.splitlines()
    if not lines or not lines[0].startswith("WEBVTT"):
        raise VTTParseError("File does not start with 'WEBVTT' header")

    turns: list[TranscriptTurn] = []
    i = 1
    while i < len(lines):
        line = lines[i].strip()
        if not line:
            i += 1
            continue
        # Optional cue identifier (a number or label on a line by itself)
        # immediately before a timestamp line — skip it.
        if "-->" not in line and i + 1 < len(lines) and "-->" in lines[i + 1]:
            i += 1
            line = lines[i].strip()
        if "-->" in line:
            timestamp = line
            text_lines: list[str] = []
            i += 1
            while i < len(lines) and lines[i].strip():
                text_lines.append(lines[i])
                i += 1
            if text_lines:
                turns.append(_parse_cue(timestamp, text_lines))
        else:
            i += 1  # NOTE / STYLE blocks or stray content — ignore

    return NormalizedTranscript(source_path=source_path, turns=turns)


def parse_file(
    path: Path,
    *,
    redactor: Redactor | None = None,
) -> NormalizedTranscript:
    """Parse a .vtt file. If ``redactor`` is given, each turn's text is
    redacted and the aggregate counts are returned on the result."""
    text = Path(path).read_text(encoding="utf-8")
    transcript = parse(text, source_path=str(path))
    if redactor is not None:
        total_counts: dict[str, int] = {}
        new_turns: list[TranscriptTurn] = []
        for t in transcript.turns:
            redacted, counts = redactor.redact(t.text)
            for k, v in counts.items():
                total_counts[k] = total_counts.get(k, 0) + v
            new_turns.append(t.model_copy(update={"text": redacted}))
        transcript = transcript.model_copy(
            update={"turns": new_turns, "redaction_counts": total_counts}
        )
    return transcript
