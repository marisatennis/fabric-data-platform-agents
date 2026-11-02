"""The gate: prove a generated fixture agrees with itself.

Generalisation of the hand-built Kingsway fixture's consistency check,
spec-driven instead of hand-coded. Four check families:

1. schemas   — golden catalogue validates against RequirementsCatalog;
               ADR frontmatter against DecisionRecord; questionnaire against
               QuestionnaireResponse; transcripts/emails parse with the
               discovery normalizers (the SAME parsers the agents use).
2. citations — every citation in the golden catalogue resolves: transcript
               quote verbatim at its timestamp, email quote in the message
               body, questionnaire ref an actual answer key.
3. data      — every planted DQ issue verifies against the emitted CSVs
               via its menu verifier (signature-exact).
4. links     — story→use-case, dq→source, silver→source, fact→silver,
               fact→dimension references all resolve.

Returns problems (empty list = fixture consistent). The workflow refuses
to call a generation "done" unless this passes — the invariant that makes
synthetic fixtures usable as ground truth.
"""

from __future__ import annotations

import csv
import re
from pathlib import Path

import yaml

from ..discovery.normalizers import email as email_norm
from ..discovery.normalizers import transcript as vtt
from ..discovery.schemas.catalog import RequirementsCatalog
from ..discovery.schemas.decision import DecisionRecord
from ..discovery.schemas.questionnaire import QuestionnaireResponse
from .dq_menu import Dataset, verify_all
from .schemas import ScenarioSpec


def _norm(s: str) -> str:
    return re.sub(r"\s+", " ", s).strip()


def check_fixture(spec: ScenarioSpec, out_dir: Path) -> list[str]:
    problems: list[str] = []

    # ---- 1. schemas -------------------------------------------------------
    cat_path = out_dir / "expected" / "requirements-catalog.yaml"
    try:
        catalog = RequirementsCatalog.model_validate(
            yaml.safe_load(cat_path.read_text()))
    except Exception as exc:  # noqa: BLE001 — report, don't crash the loop
        return [f"golden catalogue invalid: {exc}"]

    for f in sorted((out_dir / "expected" / "decisions").glob("D-*.md")):
        try:
            DecisionRecord.model_validate(yaml.safe_load(f.read_text().split("---")[1]))
        except Exception as exc:  # noqa: BLE001
            problems.append(f"{f.name}: invalid DecisionRecord: {exc}")

    intake_files = list((out_dir / "discovery-inputs" / "intake").glob("*.md"))
    if not intake_files:
        problems.append("no intake questionnaire emitted")
    else:
        try:
            q = QuestionnaireResponse.model_validate(
                yaml.safe_load(intake_files[0].read_text().split("---")[1]))
        except Exception as exc:  # noqa: BLE001
            problems.append(f"questionnaire invalid: {exc}")
            q = None

    transcripts = {}
    for m in spec.meetings:
        path = out_dir / "discovery-inputs" / "transcripts" / m.filename
        try:
            transcripts[f"{spec.sharepoint_base}/{m.filename}"] = vtt.parse_file(path)
        except Exception as exc:  # noqa: BLE001
            problems.append(f"{m.filename}: transcript does not parse: {exc}")
    emails = {}
    for e in spec.emails:
        path = out_dir / "discovery-inputs" / "emails" / e.filename
        try:
            msg = email_norm.parse_file(path)
            emails[msg.message_id] = msg
        except Exception as exc:  # noqa: BLE001
            problems.append(f"{e.filename}: email does not parse: {exc}")
    if problems:
        return problems  # citation checks would only cascade

    # ---- 2. citations -------------------------------------------------------
    def walk_citations():
        groups = [catalog.use_cases, catalog.user_stories, catalog.sources,
                  catalog.data_quality_findings, catalog.silver_entities,
                  catalog.dimensions, catalog.nfrs]
        for group in groups:
            for item in group:
                for c in item.source:
                    yield item.id, c
        for fact in catalog.facts:
            for metric in fact.metrics:
                for c in metric.source:
                    yield metric.id, c

    n = 0
    for owner_id, c in walk_citations():
        n += 1
        if c.type == "transcript":
            t = transcripts.get(c.sharepoint_url)
            if t is None:
                problems.append(f"{owner_id}: unknown transcript {c.sharepoint_url}")
                continue
            turns = [u for u in t.turns if u.start.startswith(c.timestamp)]
            if not any(_norm(c.quote) in _norm(u.text) for u in turns):
                problems.append(f"{owner_id}: quote not at {c.timestamp}: {c.quote[:50]!r}")
        elif c.type == "email":
            m = emails.get(c.message_id)
            if m is None or _norm(c.quote) not in _norm(m.body_text):
                problems.append(f"{owner_id}: email quote unresolved: {c.quote[:50]!r}")
        elif c.type == "questionnaire":
            if q is not None and c.ref not in q.answers:
                problems.append(f"{owner_id}: questionnaire ref {c.ref} missing")
    if n == 0:
        problems.append("golden catalogue has zero citations — vacuous fixture")

    # ---- 3. planted data ------------------------------------------------------
    ds: Dataset = {}
    for t in spec.tables:
        path = out_dir / "source-data" / t.system / f"{t.name}.csv"
        if not path.exists():
            problems.append(f"missing CSV {t.system}/{t.name}.csv")
            continue
        with path.open(newline="") as f:
            ds[t.name] = list(csv.DictReader(f))
    problems.extend(verify_all(ds, spec.planted))

    # ---- 4. cross-links ---------------------------------------------------------
    uc_ids = {u.id for u in catalog.use_cases}
    s_ids = {s.id for s in catalog.sources}
    se_ids = {s.id for s in catalog.silver_entities}
    dim_names = {d.name for d in catalog.dimensions}
    for st in catalog.user_stories:
        if st.use_case not in uc_ids:
            problems.append(f"{st.id}: use_case {st.use_case} unresolved")
    for d in catalog.data_quality_findings:
        if d.source_id not in s_ids:
            problems.append(f"{d.id}: source_id {d.source_id} unresolved")
    for se in catalog.silver_entities:
        for ref in se.sources:
            if ref not in s_ids:
                problems.append(f"{se.id}: source {ref} unresolved")
    for fact in catalog.facts:
        for ref in fact.source_silver_entities:
            if ref not in se_ids:
                problems.append(f"{fact.name}: silver {ref} unresolved")
        for ref in fact.conformed_dimensions:
            if ref not in dim_names:
                problems.append(f"{fact.name}: dimension {ref} unresolved")
    if len(catalog.facts) >= 2:
        shared = set(catalog.facts[0].conformed_dimensions)
        for fact in catalog.facts[1:]:
            shared &= set(fact.conformed_dimensions)
        if not shared:
            problems.append("facts share no conformed dimensions")

    return problems
