"""Kingsway discovery end-to-end eval run (live LLM).

Drives the REAL discovery intake workflow over the Kingsway fixture's raw
inputs, chronologically — exactly as an engagement would experience them —
then scores the produced catalogue against the golden reference with the
evals harness and writes a machine-readable ``run-report.json`` (consumed
by ``web/eval-dashboard/``).

    questionnaire (06-10) → kickoff.vtt (06-16) → definitions.eml (06-17)
    → deepdive.vtt (06-23) → snapshot.eml (06-24) → review.vtt (06-30)
    → signoff.eml (07-01)

Needs a live backend (LLM_BACKEND=azure_openai + AZURE_OPENAI_* env). Keep
out of CI — this is a live harness in the scripts/ tradition.

Usage:
    python scripts/run_kingsway_discovery_e2e.py --out <run-dir>
"""

from __future__ import annotations

import argparse
import asyncio
import json
import re
import sys
import time
from datetime import date
from pathlib import Path

import yaml

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "src"))

from data_platform_agents.core.runtime import AgentRuntime  # noqa: E402
from data_platform_agents.discovery.repo import EngagementRepo  # noqa: E402
from data_platform_agents.discovery.scaffolder import scaffold_engagement  # noqa: E402
from data_platform_agents.discovery.workflows.intake import DiscoveryIntakeWorkflow  # noqa: E402
from data_platform_agents.evals.catalog_diff import diff_catalogs  # noqa: E402
from data_platform_agents.discovery.schemas.catalog import RequirementsCatalog  # noqa: E402

FIXTURE = REPO / "examples" / "engagements" / "kingsway"
SP = "https://kpmguk.sharepoint.com/sites/kingsway"

# (kind, path, artifact_ref, today) in strict chronological order
ARTIFACTS = [
    ("questionnaire",
     FIXTURE / "discovery-inputs/intake/2026-06-10-kingsway-intake.md",
     f"{SP}/intake/2026-06-10-kingsway-intake.md", date(2026, 6, 10)),
    ("transcript",
     FIXTURE / "discovery-inputs/transcripts/kickoff-2026-06-16.vtt",
     f"{SP}/transcripts/kickoff-2026-06-16.vtt", date(2026, 6, 16)),
    ("email",
     FIXTURE / "discovery-inputs/emails/2026-06-17-net-revenue-definition.eml",
     f"{SP}/emails/2026-06-17-net-revenue-definition.eml", date(2026, 6, 17)),
    ("transcript",
     FIXTURE / "discovery-inputs/transcripts/stock-deepdive-2026-06-23.vtt",
     f"{SP}/transcripts/stock-deepdive-2026-06-23.vtt", date(2026, 6, 23)),
    ("email",
     FIXTURE / "discovery-inputs/emails/2026-06-24-stock-snapshot-clarification.eml",
     f"{SP}/emails/2026-06-24-stock-snapshot-clarification.eml", date(2026, 6, 24)),
    ("transcript",
     FIXTURE / "discovery-inputs/transcripts/design-review-2026-06-30.vtt",
     f"{SP}/transcripts/design-review-2026-06-30.vtt", date(2026, 6, 30)),
    ("email",
     FIXTURE / "discovery-inputs/emails/2026-07-01-scope-signoff.eml",
     f"{SP}/emails/2026-07-01-scope-signoff.eml", date(2026, 7, 1)),
]


def _catalog_text(cat: RequirementsCatalog) -> str:
    return json.dumps(cat.model_dump(mode="json"), ensure_ascii=False).lower()


def trap_checks(cat: RequirementsCatalog) -> list[dict]:
    """The behavioural checks the golden diff can't express."""
    text = _catalog_text(cat)
    oq_text = " ".join(
        (o.question + " " + o.surfaced_from).lower() for o in cat.open_questions)
    checks = [
        {
            "id": "trap-erp-budget",
            "name": "Out-of-scope ERP budget number NOT extracted",
            "passed": ("eight hundred grand" not in text
                       and "erp upgrade" not in text and "800,000" not in text),
            "detail": "kickoff 00:19:07 closing tangent is false-positive bait",
        },
        {
            "id": "contradiction-lfl",
            "name": "Like-for-like definition contradiction surfaced",
            "passed": bool(re.search(r"like[- ]for[- ]like|lfl|refit", oq_text)),
            "detail": "kickoff 00:03:18 vs design-review 00:02:15",
        },
        {
            "id": "contradiction-snapshot",
            "name": "Snapshot-timing contradiction surfaced",
            "passed": bool(re.search(r"snapshot|opening position|previous", oq_text)),
            "detail": "deep-dive 00:02:48 vs 00:03:05 (+ Tom's email)",
        },
        {
            "id": "supplier-funding-open",
            "name": "Supplier-funded markdown stays OPEN (email approves revenue only)",
            "passed": bool(re.search(r"supplier[- ]fund", oq_text)),
            "detail": "Mark's email explicitly does not settle it",
        },
        {
            "id": "scd2-product",
            "name": "Product price history need captured (SCD2 signal)",
            "passed": bool(re.search(r"scd2|type[- ]two|price history|effective[- ]dated",
                                     text)),
            "detail": "Merlin overwrites in place; margin needs cost-at-sale",
        },
        {
            "id": "conformed-dims",
            "name": "Conformed store/product contract appears",
            "passed": bool(re.search(r"conform|same store and product|d_store", text)),
            "detail": "Sarah, design review 00:06:45",
        },
    ]
    return checks


async def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--out", required=True, help="Run directory (created)")
    parser.add_argument("--max-artifacts", type=int, default=len(ARTIFACTS),
                        help="Ingest only the first N artifacts (debugging)")
    args = parser.parse_args()

    run_dir = Path(args.out).resolve()
    run_dir.mkdir(parents=True, exist_ok=True)
    eng_dir = run_dir / "engagement"

    scaffold_engagement(
        target_dir=eng_dir, client="Kingsway Retail Group",
        project="Fabric Data Platform — Sales & Stock Analytics",
        start_date=date(2026, 6, 15), git_init=False)
    repo = EngagementRepo(eng_dir)
    runtime = AgentRuntime()
    wf = DiscoveryIntakeWorkflow(runtime)

    report: dict = {
        "run": {
            "fixture": "kingsway",
            "backend": runtime.backend_name,
            "started_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
        },
        "artifacts": [],
    }

    for kind, path, ref, today in ARTIFACTS[: args.max_artifacts]:
        raw: str | bytes = path.read_bytes() if kind == "email" else path.read_text()
        t0 = time.time()
        print(f"→ ingesting {kind}: {path.name}", flush=True)
        summary = await wf.run(raw=raw, kind=kind, repo=repo,
                               engagement_id="kingsway", artifact_ref=ref, today=today)
        entry = {
            "artifact": path.name,
            "kind": kind,
            "seconds": round(time.time() - t0, 1),
            "stages": [s.model_dump(mode="json") for s in summary.stages],
            "extracted": summary.extracted,
            "requirements_added": summary.requirements_added,
            "contradictions_open_questions": summary.contradictions_open_questions,
            "decisions_proposed": summary.decisions_proposed,
            "error": summary.error,
        }
        report["artifacts"].append(entry)
        status = "ERROR: " + summary.error if summary.error else "ok"
        print(f"  {status} ({entry['seconds']}s, extracted={summary.extracted})",
              flush=True)
        # keep going on stage errors — partial catalogues still score

    # ---- score against the golden -----------------------------------------
    produced = repo.read_catalog()
    golden = RequirementsCatalog.model_validate(
        yaml.safe_load((FIXTURE / "expected" / "requirements-catalog.yaml").read_text()))
    diff = diff_catalogs(produced, golden)
    report["eval"] = {
        "ok": diff.ok,
        "counts": diff.counts(),
        "sections": [
            {
                "section": s.section,
                "matched": s.matched,
                "missing": [str(m) for m in s.missing],
                "extra": [str(e) for e in s.extra],
                "changed": [str(c) for c in s.changed],
            }
            for s in diff.sections
        ],
    }
    report["traps"] = trap_checks(produced)
    report["produced_counts"] = {
        "use_cases": len(produced.use_cases),
        "user_stories": len(produced.user_stories),
        "sources": len(produced.sources),
        "dq_findings": len(produced.data_quality_findings),
        "open_questions": len(produced.open_questions),
        "decisions": len(produced.decision_log_index),
        "nfrs": len(produced.nfrs),
    }
    report["run"]["finished_at"] = time.strftime("%Y-%m-%dT%H:%M:%S")

    (run_dir / "run-report.json").write_text(json.dumps(report, indent=2))
    print(f"\nreport: {run_dir / 'run-report.json'}")
    print(f"eval ok={diff.ok} counts={diff.counts()}")
    print(f"traps passed: {sum(1 for t in report['traps'] if t['passed'])}"
          f"/{len(report['traps'])}")
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
