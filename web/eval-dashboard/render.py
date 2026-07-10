#!/usr/bin/env python3
"""Render an e2e eval run-report.json into the eval dashboard.

Third web surface (see ../README.md): the *scorecard of an agent run* —
what the discovery pipeline produced vs the golden reference, which traps
it dodged, and how each ingestion behaved. Self-contained output (data is
inlined), themed from ../brand like the other surfaces.

Usage:
    python web/eval-dashboard/render.py <run-report.json> [-o index.html]

The report shape is produced by scripts/run_kingsway_discovery_e2e.py.
"""

from __future__ import annotations

import argparse
import html
import json
from pathlib import Path

HERE = Path(__file__).parent


def esc(s) -> str:
    return html.escape("" if s is None else str(s), quote=False)


def pill(ok: bool, yes="PASS", no="FAIL") -> str:
    cls = "ok" if ok else "bad"
    return f'<span class="pill {cls}">{yes if ok else no}</span>'


def tile(label: str, value: str, sub: str = "", tone: str = "") -> str:
    return (f'<div class="tile {tone}"><div class="tile-v">{esc(value)}</div>'
            f'<div class="tile-l">{esc(label)}</div>'
            f'<div class="tile-s">{esc(sub)}</div></div>')


def id_list(ids: list, cls: str) -> str:
    if not ids:
        return '<span class="muted">—</span>'
    return " ".join(f'<code class="{cls}">{esc(i)}</code>' for i in ids)


def render(report: dict) -> str:
    run = report["run"]
    ev = report.get("eval", {})
    counts = ev.get("counts", {})
    traps = report.get("traps", [])
    arts = report.get("artifacts", [])

    total_items = counts.get("matched", 0) + counts.get("missing", 0)
    match_pct = round(100 * counts.get("matched", 0) / total_items) if total_items else 0
    traps_ok = sum(1 for t in traps if t["passed"])
    arts_ok = sum(1 for a in arts if not a.get("error"))

    tiles = "".join([
        tile("golden items matched", f"{match_pct}%",
             f"{counts.get('matched', 0)} of {total_items}",
             "good" if match_pct >= 70 else ("warn" if match_pct >= 40 else "bad")),
        tile("traps dodged", f"{traps_ok}/{len(traps)}",
             "behavioural checks",
             "good" if traps_ok == len(traps) else ("warn" if traps_ok else "bad")),
        tile("ingestions clean", f"{arts_ok}/{len(arts)}",
             "artifacts through the pipeline",
             "good" if arts_ok == len(arts) else "warn"),
        tile("hallucinated items", str(counts.get("extra", 0)),
             "produced, not in golden",
             "good" if not counts.get("extra") else "warn"),
        tile("changed items", str(counts.get("changed", 0)),
             "matched id, wrong attributes",
             "good" if not counts.get("changed") else "warn"),
    ])

    sections_rows = "".join(
        f"<tr><td>{esc(s['section'])}</td>"
        f"<td class='num'>{s['matched']}</td>"
        f"<td>{id_list(s['missing'], 'miss')}</td>"
        f"<td>{id_list(s['extra'], 'extra')}</td>"
        f"<td>{id_list(s['changed'], 'chg')}</td></tr>"
        for s in ev.get("sections", []))

    trap_rows = "".join(
        f"<tr><td>{pill(t['passed'])}</td><td><b>{esc(t['name'])}</b>"
        f"<div class='muted'>{esc(t['detail'])}</div></td></tr>"
        for t in traps)

    art_rows = ""
    for a in arts:
        stages = " ".join(
            f'<span class="stage {s["status"]}" title="{esc(s.get("detail", ""))}">'
            f'{esc(s["name"])}</span>'
            for s in a.get("stages", []))
        err = (f'<div class="err">{esc(a["error"])}</div>' if a.get("error") else "")
        art_rows += (
            f"<tr><td><b>{esc(a['artifact'])}</b><div class='muted'>{esc(a['kind'])}"
            f" · {a['seconds']}s</div>{err}</td>"
            f"<td class='num'>{a.get('extracted', 0)}</td>"
            f"<td class='num'>{a.get('requirements_added', 0)}</td>"
            f"<td class='num'>{a.get('contradictions_open_questions', 0)}</td>"
            f"<td class='num'>{a.get('decisions_proposed', 0)}</td>"
            f"<td>{stages}</td></tr>")

    pc = report.get("produced_counts", {})
    produced_row = " · ".join(f"{k.replace('_', ' ')}: <b>{v}</b>" for k, v in pc.items())

    verdict = pill(bool(ev.get("ok")), "GOLDEN MATCH", "DIVERGES FROM GOLDEN")

    return f"""<!doctype html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>Eval dashboard — {esc(run.get('fixture'))}</title>
<link rel="stylesheet" href="../brand/theme.css">
<link rel="icon" href="../brand/favicon.svg">
<style>
body{{margin:0;background:var(--bg);color:var(--ink);font-family:Arial,Helvetica,sans-serif}}
header{{background:var(--navy);color:#fff;padding:26px 32px;display:flex;align-items:center;gap:18px}}
header img{{height:34px}}
header .sub{{opacity:.8;font-size:13px;margin-top:4px}}
main{{max-width:1100px;margin:0 auto;padding:28px 24px 60px}}
h2{{margin:34px 0 12px;font-size:17px;color:var(--navy)}}
.tiles{{display:grid;grid-template-columns:repeat(auto-fit,minmax(170px,1fr));gap:14px}}
.tile{{background:var(--card);border:1px solid var(--line);border-radius:10px;padding:16px}}
.tile-v{{font-size:30px;font-weight:700}}
.tile-l{{font-size:12px;text-transform:uppercase;letter-spacing:.04em;color:var(--slate);margin-top:2px}}
.tile-s{{font-size:12px;color:var(--slate);margin-top:4px}}
.tile.good .tile-v{{color:var(--good)}} .tile.warn .tile-v{{color:var(--warn)}} .tile.bad .tile-v{{color:var(--bad)}}
table{{width:100%;border-collapse:collapse;background:var(--card);border:1px solid var(--line);border-radius:10px;overflow:hidden}}
th{{text-align:left;font-size:11px;text-transform:uppercase;letter-spacing:.05em;color:var(--slate);padding:10px 12px;border-bottom:1px solid var(--line);background:#fbfcfe}}
td{{padding:10px 12px;border-bottom:1px solid var(--line);vertical-align:top;font-size:14px}}
td.num{{text-align:right;font-variant-numeric:tabular-nums}}
.pill{{display:inline-block;padding:2px 10px;border-radius:999px;font-size:11px;font-weight:700}}
.pill.ok{{background:#e7f6ef;color:var(--good)}} .pill.bad{{background:#fdecec;color:var(--bad)}}
code{{font-size:12px;padding:1px 6px;border-radius:6px;background:#eef2f9}}
code.miss{{background:#fdecec;color:var(--bad)}} code.extra{{background:#fff7ed;color:var(--warn)}} code.chg{{background:#eef2ff;color:var(--navy2)}}
.stage{{display:inline-block;font-size:11px;padding:2px 8px;border-radius:6px;background:#e7f6ef;color:var(--good);margin:1px}}
.stage.failed{{background:#fdecec;color:var(--bad)}} .stage.skipped{{background:var(--kpmg-grey);color:var(--slate)}}
.muted{{color:var(--slate);font-size:12px}}
.err{{color:var(--bad);font-size:12px;margin-top:4px}}
.meta{{font-size:13px;color:var(--slate);margin-top:6px}}
</style></head><body>
<header>
  <img src="../brand/logo.svg" alt="KPMG">
  <div>
    <div style="font-size:20px;font-weight:700">Discovery e2e eval — {esc(run.get('fixture'))} {verdict}</div>
    <div class="sub">backend: {esc(run.get('backend'))} · {esc(run.get('started_at'))} → {esc(run.get('finished_at'))}</div>
  </div>
</header>
<main>
  <div class="tiles" style="margin-top:8px">{tiles}</div>
  <div class="meta">Produced catalogue: {produced_row}</div>

  <h2>Golden diff by section <span class="muted">(match by content, ids are labels — see evals/catalog_diff.py)</span></h2>
  <table><tr><th>section</th><th>matched</th><th>missing (in golden, not produced)</th><th>extra (hallucinated)</th><th>changed</th></tr>
  {sections_rows}</table>

  <h2>Behavioural traps</h2>
  <table><tr><th style="width:90px">result</th><th>check</th></tr>{trap_rows}</table>

  <h2>Ingestion timeline</h2>
  <table><tr><th>artifact</th><th>extracted</th><th>stories +</th><th>OQs +</th><th>decisions</th><th>stages</th></tr>
  {art_rows}</table>
</main></body></html>"""


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("report", help="Path to run-report.json")
    ap.add_argument("-o", "--out", default=str(HERE / "index.html"))
    args = ap.parse_args()
    report = json.loads(Path(args.report).read_text())
    Path(args.out).write_text(render(report))
    print(f"rendered {args.out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
