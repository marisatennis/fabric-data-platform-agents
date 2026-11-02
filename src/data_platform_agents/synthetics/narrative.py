"""Narrative writers: spec → transcripts (.vtt), emails (.eml), intake.

The contract that matters: **every QuoteSpec is embedded VERBATIM** — as a
cue spoken by its speaker in its meeting, or a body line of its email. The
artefact emitter later cites only quote-bank entries, and resolves
transcript timestamps by *reading the generated files back* — so citation
integrity is constructive, then still checked by the fixture checker.

This module ships the deterministic template writer: facilitator prompts,
connective tissue, small-talk noise (with an out-of-scope trap number), and
the quotes woven in. It is intentionally plainer prose than a human (or the
future LLM writer, #TBD) would produce — but every structural property the
discovery agents are tested on (WebVTT cues, speakers, verbatim quotes,
contradictions across meetings, RFC-5322 emails) is exact. An LLM writer
must satisfy the same post-check: quotes verbatim or the repair loop rejects
the draft.
"""

from __future__ import annotations

import random
from datetime import timedelta
from pathlib import Path

import yaml

from .schemas import EmailSpec, MeetingSpec, ScenarioSpec

FACILITATOR = "Rachel Adams"  # Delivery Partner-side facilitator present in every meeting

_PROMPTS = [
    "Let me make sure we capture that properly — go on.",
    "That's useful. Say more about how that works today.",
    "Okay. And who owns that decision on your side?",
    "Understood. I'll note that and we can firm it up in the design review.",
    "Right — and what does that mean for the numbers people actually see?",
]
_ACKS = [
    "That matches what the questionnaire said.",
    "Noted — that goes straight in the catalogue.",
    "Good, that's exactly the level of detail we need.",
    "We'll want that in writing at some point, but noted.",
]
_NOISE_OPEN = [
    "Sorry, the meeting room booking clashed again — we're good now.",
    "Can everyone see the screen? The guest Wi-Fi dropped for a second.",
]
_NOISE_CLOSE = [
    "Completely separate topic, but the office refit budget finally cleared —"
    " four hundred grand, if anyone's counting. Different meeting though.",
    "And before anyone asks, the canteen coffee machine is still broken.",
]


def _fmt_ts(seconds: float) -> str:
    h = int(seconds // 3600)
    m = int(seconds % 3600 // 60)
    s = seconds % 60
    return f"{h:02d}:{m:02d}:{s:06.3f}"


def write_transcripts(spec: ScenarioSpec, out_dir: Path) -> None:
    """One .vtt per meeting: WEBVTT, monotonic cues, <v Speaker> tags."""
    rng = random.Random(f"{spec.brief.seed}:narrative")
    tdir = out_dir / "discovery-inputs" / "transcripts"
    tdir.mkdir(parents=True, exist_ok=True)

    for meeting in spec.meetings:
        quotes = [q for q in spec.quotes
                  if q.channel == "meeting" and q.meeting == meeting.key]
        cues: list[tuple[str, str]] = []
        cues.append((FACILITATOR,
                     f"Right, we're recording. This is the {meeting.title} for the "
                     f"{spec.brief.client_name} data platform engagement, "
                     f"{meeting.meeting_date.strftime('%A %d %B %Y')}."))
        cues.append((FACILITATOR,
                     "In the room: " + ", ".join(meeting.attendees) + "."))
        cues.append((meeting.attendees[0], rng.choice(_NOISE_OPEN)))
        for q in quotes:
            cues.append((FACILITATOR, rng.choice(_PROMPTS)))
            cues.append((q.speaker, q.text))
            if rng.random() < 0.5:
                cues.append((FACILITATOR, rng.choice(_ACKS)))
        cues.append((rng.choice(meeting.attendees), rng.choice(_NOISE_CLOSE)))
        cues.append((FACILITATOR,
                     "Good session. I'll circulate notes and actions. "
                     "Stopping the recording now — thanks everyone."))

        lines = ["WEBVTT", ""]
        t = 4.0
        for speaker, text in cues:
            dur = min(18.0, max(4.0, len(text) / 14))
            lines.append(f"{_fmt_ts(t)} --> {_fmt_ts(t + dur)}")
            lines.append(f"<v {speaker}>{text}")
            lines.append("")
            t += dur + rng.uniform(0.4, 6.0)
        (tdir / meeting.filename).write_text("\n".join(lines))


def write_emails(spec: ScenarioSpec, out_dir: Path) -> None:
    """One RFC-5322 .eml per EmailSpec, quotes embedded as body lines."""
    edir = out_dir / "discovery-inputs" / "emails"
    edir.mkdir(parents=True, exist_ok=True)
    for em in spec.emails:
        quotes = [q for q in spec.quotes
                  if q.channel == "email" and q.email == em.key]
        sent = em.sent_date.strftime("%a, %d %b %Y 10:15:00 +0100")
        to_addr = spec.email_for(em.to_person)
        from_addr = spec.email_for(em.from_person)
        cc = ", ".join(f"{n} <{spec.email_for(n)}>" for n in em.cc)
        body: list[str] = [f"{em.to_person.split()[0]},", ""]
        body += em.context_lines + [""] if em.context_lines else []
        for q in quotes:
            body.append(q.text)
            body.append("")
        body += ["Regards,", em.from_person.split()[0], "",
                 em.from_person, spec.brief.client_name]
        headers = [
            f"Message-ID: {em.message_id}",
            f"Date: {sent}",
            f"From: {em.from_person} <{from_addr}>",
            f"To: {em.to_person} <{to_addr}>",
        ]
        if cc:
            headers.append(f"Cc: {cc}")
        headers += [
            f"Subject: {em.subject}",
            "MIME-Version: 1.0",
            'Content-Type: text/plain; charset="utf-8"',
            "Content-Transfer-Encoding: 7bit",
        ]
        (edir / em.filename).write_text("\n".join(headers) + "\n\n" + "\n".join(body) + "\n")


def write_questionnaire(spec: ScenarioSpec, out_dir: Path) -> Path:
    """Intake questionnaire markdown with schema-valid frontmatter."""
    idir = out_dir / "discovery-inputs" / "intake"
    idir.mkdir(parents=True, exist_ok=True)
    submitted = spec.brief.start_date - timedelta(days=5)
    fname = f"{submitted.isoformat()}-{spec.brief.engagement_key}-intake.md"
    fm = {
        "template_version": "0.1",
        "template_type": "client-intake-questionnaire",
        "submitted_by": f"{spec.brief.people[0].name} ({spec.brief.client_name})",
        "submitted_on": submitted.isoformat(),
        "answers": dict(spec.questionnaire_answers),
        "attachments": [],
    }
    text = "---\n" + yaml.safe_dump(fm, sort_keys=False, allow_unicode=True) + "---\n\n"
    text += ("> Submitted ahead of kickoff. Data-quality notes under Q4.9 are the\n"
             "> client's starting list — profiling should treat them as leads.\n")
    path = idir / fname
    path.write_text(text)
    return path


def verify_quotes_embedded(spec: ScenarioSpec, out_dir: Path) -> list[str]:
    """The post-check every narrative writer (template or LLM) must pass."""
    import re

    def norm(s: str) -> str:
        return re.sub(r"\s+", " ", s).strip()

    problems: list[str] = []
    meeting_text: dict[str, str] = {}
    for m in spec.meetings:
        p = out_dir / "discovery-inputs" / "transcripts" / m.filename
        meeting_text[m.key] = norm(p.read_text()) if p.exists() else ""
    email_text: dict[str, str] = {}
    for e in spec.emails:
        p = out_dir / "discovery-inputs" / "emails" / e.filename
        email_text[e.key] = norm(p.read_text()) if p.exists() else ""

    for q in spec.quotes:
        hay = meeting_text.get(q.meeting, "") if q.channel == "meeting" \
            else email_text.get(q.email, "")
        if norm(q.text) not in hay:
            problems.append(f"{q.quote_id}: quote not embedded verbatim in "
                            f"{q.meeting or q.email}: {q.text[:50]!r}")
    return problems
