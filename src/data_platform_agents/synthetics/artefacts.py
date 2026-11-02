"""Golden-artefact emitter: spec + generated inputs → expected/.

Order matters: this runs AFTER the narrative writer, because transcript
citation timestamps are resolved by parsing the .vtt files that were
actually written (via the discovery normalizer — the same parser the
agents use). Nothing is invented: a citation the emitter cannot resolve to
a real cue is a hard error, not a warning.

Emits:
- ``expected/requirements-catalog.yaml``  — validated against
  :class:`~..discovery.schemas.catalog.RequirementsCatalog` before writing;
- ``expected/decisions/D-*.md``           — validated ADRs with evidence
  pointing at real cues / real emails.
"""

from __future__ import annotations

import re
from pathlib import Path

import yaml

from ..discovery.normalizers import transcript as vtt
from ..discovery.schemas.catalog import RequirementsCatalog
from ..discovery.schemas.decision import DecisionRecord
from .schemas import QuoteSpec, ScenarioSpec


def _norm(s: str) -> str:
    return re.sub(r"\s+", " ", s).strip()


class QuoteResolver:
    """Resolve quote-bank entries to citation dicts against generated files."""

    def __init__(self, spec: ScenarioSpec, out_dir: Path):
        self.spec = spec
        self._cues: dict[str, list] = {}
        for m in spec.meetings:
            path = out_dir / "discovery-inputs" / "transcripts" / m.filename
            self._cues[m.key] = vtt.parse_file(path).turns

    def citation(self, q: QuoteSpec) -> dict:
        if q.channel == "email":
            em = next(e for e in self.spec.emails if e.key == q.email)
            return {"type": "email", "message_id": em.message_id, "quote": q.text}
        meeting = next(m for m in self.spec.meetings if m.key == q.meeting)
        for turn in self._cues[q.meeting]:
            if turn.speaker == q.speaker and _norm(q.text) in _norm(turn.text):
                return {
                    "type": "transcript",
                    "sharepoint_url": f"{self.spec.sharepoint_base}/{meeting.filename}",
                    "timestamp": turn.start.split(".")[0],
                    "quote": q.text,
                }
        raise ValueError(f"{q.quote_id}: not found as a cue by {q.speaker} "
                         f"in {meeting.filename} — narrative writer broke the contract")

    def evidence(self, q: QuoteSpec) -> dict:
        """ApprovalEvidence dict for decision records."""
        if q.channel == "email":
            em = next(e for e in self.spec.emails if e.key == q.email)
            return {
                "type": "email",
                "message_id": em.message_id,
                "subject": em.subject,
                "from": self.spec.email_for(em.from_person),
                "received_at": f"{em.sent_date.isoformat()}T10:15:00+01:00",
                "quote": q.text,
            }
        cit = self.citation(q)
        meeting = next(m for m in self.spec.meetings if m.key == q.meeting)
        return {
            "type": "meeting",
            "meeting_id": meeting.filename.rsplit(".", 1)[0],
            "sharepoint_url": cit["sharepoint_url"],
            "timestamp": cit["timestamp"],
            "speaker": q.speaker,
            "quote": q.text,
        }


def _items(spec: ScenarioSpec, kind: str) -> list:
    return [i for i in spec.items if i.kind == kind]


def emit_expected(spec: ScenarioSpec, out_dir: Path) -> Path:
    resolver = QuoteResolver(spec, out_dir)

    def payload_with_sources(item) -> dict:
        d = dict(item.payload)
        d["source"] = (
            [{"type": "questionnaire", "ref": ref} for ref in item.q_refs]
            + [resolver.citation(spec.quote(qid)) for qid in item.quote_ids]
        )
        return d

    # facts get their metrics nested (metric items carry payload["fact"])
    facts = []
    for f in _items(spec, "fact"):
        fd = dict(f.payload)
        fd["metrics"] = [payload_with_sources(m) for m in _items(spec, "metric")
                         if m.payload.get("fact") == f.payload["name"]]
        for m in fd["metrics"]:
            m.pop("fact", None)
        facts.append(fd)

    submitted = spec.brief.start_date
    catalog = {
        "frontmatter": {
            "template_version": "0.2",
            "template_type": "requirements-catalog",
            "engagement": {
                "client": spec.brief.client_name,
                "project": spec.brief.project_name,
                "start_date": spec.brief.start_date.isoformat(),
            },
            "phase": "design_refinement",
            "status": "in-review",
            "linked_questionnaire": "00-intake/responses/intake.md",
            "linked_decisions_dir": "03-decisions/records",
        },
        "use_cases": [payload_with_sources(i) for i in _items(spec, "use_case")],
        "user_stories": [payload_with_sources(i) for i in _items(spec, "user_story")],
        "sources": [payload_with_sources(i) for i in _items(spec, "source")],
        "data_quality_findings": [payload_with_sources(i) for i in _items(spec, "dq")],
        "silver_entities": [payload_with_sources(i) for i in _items(spec, "silver")],
        "facts": facts,
        "dimensions": [payload_with_sources(i) for i in _items(spec, "dimension")],
        "nfrs": [payload_with_sources(i) for i in _items(spec, "nfr")],
        "open_questions": [dict(i.payload) for i in _items(spec, "open_question")],
        "decision_log_index": [
            {
                "id": d.dec_id, "title": d.title, "status": "approved",
                "date_decided": d.date_decided.isoformat(),
                "approver": d.approver, "affects": d.affects,
            }
            for d in spec.decisions
        ],
    }
    RequirementsCatalog.model_validate(catalog)  # refuse to write junk

    exp = out_dir / "expected"
    exp.mkdir(parents=True, exist_ok=True)
    header = ("# GOLDEN REFERENCE — generated by the synthetics suite.\n"
              "# Diff agent output against this (dp-eval catalog). Validated\n"
              "# against discovery/schemas/catalog.py at generation time.\n")
    path = exp / "requirements-catalog.yaml"
    path.write_text(header + yaml.safe_dump(
        catalog, sort_keys=False, allow_unicode=True, width=88))

    # --- decision records -------------------------------------------------
    ddir = exp / "decisions"
    ddir.mkdir(exist_ok=True)
    for d in spec.decisions:
        fm = {
            "id": d.dec_id,
            "title": d.title,
            "template_version": "0.1",
            "status": "approved",
            "date_proposed": d.date_proposed.isoformat(),
            "date_decided": d.date_decided.isoformat(),
            "proposer": {"name": d.proposer,
                         "role": spec.person(d.proposer).role,
                         "email": spec.email_for(d.proposer)},
            "approver": {"name": d.approver, "role": d.approver_role,
                         "email": spec.email_for(d.approver)},
            "affects_requirements": [a for a in d.affects if not a.startswith("S-")],
            "affects_sources": [a for a in d.affects if a.startswith("S-")],
            "approval_evidence": [resolver.evidence(spec.quote(qid))
                                  for qid in d.evidence_quotes],
        }
        DecisionRecord.model_validate(fm)
        slug = re.sub(r"[^a-z0-9]+", "-", d.title.lower()).strip("-")[:48]
        body = (f"\n## Context\n{d.context or d.title}\n\n"
                f"## Decision\n{d.title}.\n\n"
                f"## Consequences\n{d.consequences or 'See affected items.'}\n")
        (ddir / f"{d.dec_id}-{slug}.md").write_text(
            "---\n" + yaml.safe_dump(fm, sort_keys=False, allow_unicode=True)
            + "---\n" + body)
    return path
