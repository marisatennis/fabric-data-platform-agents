#!/usr/bin/env python3
"""Render e2e eval run-reports into the eval dashboard.

Generic over runs: point it at one or more ``run-report.json`` files (default:
everything in ``data/``) and it renders one scorecard page per run plus an
``index.html`` runs overview. Nothing engagement-specific is hardcoded — the
fixture name, backend, suite and counts all come from the report.

    python web/eval-dashboard/render.py                 # render data/*.json
    python web/eval-dashboard/render.py path/to/report.json

Report shape: scripts/run_kingsway_discovery_e2e.py (any harness emitting the
same shape can feed this — `run`, `artifacts`, `eval`, `traps`,
`produced_counts`).
"""

from __future__ import annotations

import argparse
import html
import json
from pathlib import Path

HERE = Path(__file__).parent


def esc(s) -> str:
    return html.escape("" if s is None else str(s), quote=False)


# ---------------------------------------------------------------------------
# shared shell
# ---------------------------------------------------------------------------

CSS = """
:root{
  --accent:var(--kpmg-cobalt,#1E49E2); --accent-2:var(--kpmg-violet,#7213EA);
  --ink:#0f172a; --slate:#64748b; --faint:#94a3b8;
  --bg:#f4f6fb; --card:#ffffff; --line:#e6eaf2;
  --good:#16a34a; --warn:#d97706; --bad:#dc2626;
  --r:16px; --shadow:0 1px 2px rgba(15,23,42,.05),0 8px 24px -12px rgba(15,23,42,.12);
}
*{box-sizing:border-box}
body{margin:0;background:var(--bg);color:var(--ink);
  font:15px/1.55 ui-sans-serif,-apple-system,"Segoe UI",Inter,Roboto,Helvetica,Arial,sans-serif;
  -webkit-font-smoothing:antialiased}
a{color:var(--accent);text-decoration:none} a:hover{text-decoration:underline}
.topbar{position:sticky;top:0;z-index:9;background:rgba(255,255,255,.85);backdrop-filter:blur(8px);
  border-bottom:1px solid var(--line);display:flex;align-items:center;gap:14px;padding:12px 28px}
.topbar img{height:26px}
.topbar .crumb{font-size:13px;color:var(--slate)}
.hero{background:linear-gradient(120deg,var(--accent),var(--accent-2));color:#fff;padding:40px 28px 46px}
.hero .wrap,main{max-width:1080px;margin:0 auto}
.hero h1{margin:0 0 6px;font-size:26px;font-weight:800;letter-spacing:-.02em}
.hero .sub{opacity:.85;font-size:14px}
main{padding:0 24px 72px}
.cards{display:grid;grid-template-columns:repeat(auto-fit,minmax(180px,1fr));gap:16px;margin-top:-30px}
.card{background:var(--card);border:1px solid var(--line);border-radius:var(--r);
  box-shadow:var(--shadow);padding:18px 18px 16px}
.kpi .v{font-size:32px;font-weight:800;letter-spacing:-.02em}
.kpi .l{font-size:12px;font-weight:600;text-transform:uppercase;letter-spacing:.06em;color:var(--slate);margin-top:2px}
.kpi .s{font-size:12.5px;color:var(--faint);margin-top:6px}
.kpi.good .v{color:var(--good)} .kpi.warn .v{color:var(--warn)} .kpi.bad .v{color:var(--bad)}
.bar{height:6px;border-radius:99px;background:#eef1f7;margin-top:10px;overflow:hidden}
.bar i{display:block;height:100%;border-radius:99px;background:var(--accent)}
.kpi.good .bar i{background:var(--good)} .kpi.warn .bar i{background:var(--warn)} .kpi.bad .bar i{background:var(--bad)}
h2{margin:44px 0 14px;font-size:18px;font-weight:750;letter-spacing:-.01em}
h2 .note{font-size:13px;font-weight:450;color:var(--slate);margin-left:8px}
.panel{background:var(--card);border:1px solid var(--line);border-radius:var(--r);box-shadow:var(--shadow);overflow:hidden}
table{width:100%;border-collapse:collapse}
th{text-align:left;font-size:11.5px;font-weight:650;text-transform:uppercase;letter-spacing:.06em;
  color:var(--slate);padding:12px 16px;border-bottom:1px solid var(--line);background:#fafbfe}
td{padding:12px 16px;border-bottom:1px solid var(--line);vertical-align:top;font-size:14px}
tr:last-child td{border-bottom:0}
td.num{text-align:right;font-variant-numeric:tabular-nums;font-weight:650}
.chip{display:inline-block;font-size:12px;font-weight:600;padding:2px 9px;border-radius:8px;margin:1px 2px}
.chip.miss{background:#fef2f2;color:var(--bad)} .chip.extra{background:#fffbeb;color:var(--warn)}
.chip.chg{background:#eef2ff;color:var(--accent)}
.badge{display:inline-flex;align-items:center;gap:6px;padding:3px 12px;border-radius:999px;font-size:12px;font-weight:700}
.badge.ok{background:#ecfdf5;color:var(--good)} .badge.bad{background:#fef2f2;color:var(--bad)}
.badge.hero-badge{background:rgba(255,255,255,.16);color:#fff;font-size:13px;margin-left:10px;vertical-align:4px}
.stage{display:inline-block;font-size:11.5px;font-weight:600;padding:2px 9px;border-radius:8px;
  background:#ecfdf5;color:var(--good);margin:1px}
.stage.failed{background:#fef2f2;color:var(--bad)} .stage.skipped{background:#f1f5f9;color:var(--slate)}
.muted{color:var(--slate);font-size:12.5px}
.err{color:var(--bad);font-size:12.5px;margin-top:4px}
.check{display:flex;gap:14px;padding:14px 16px;border-bottom:1px solid var(--line);align-items:flex-start}
.check:last-child{border-bottom:0}
.check .ico{width:26px;height:26px;border-radius:8px;display:grid;place-items:center;font-weight:800;flex:none}
.check.ok .ico{background:#ecfdf5;color:var(--good)} .check.bad .ico{background:#fef2f2;color:var(--bad)}
.runcard{display:block;color:inherit;transition:transform .12s ease}
.runcard:hover{transform:translateY(-2px);text-decoration:none}
footer{max-width:1080px;margin:40px auto 0;padding:0 24px;color:var(--faint);font-size:12.5px}
"""


def shell(title: str, crumb: str, hero: str, body: str) -> str:
    return f"""<!doctype html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>{esc(title)}</title>
<link rel="stylesheet" href="../brand/theme.css">
<link rel="icon" href="../brand/favicon.svg">
<style>{CSS}</style></head><body>
<div class="topbar"><img src="../brand/logo.svg" alt="logo">
  <div class="crumb">{crumb}</div></div>
<div class="hero"><div class="wrap">{hero}</div></div>
<main>{body}</main>
<footer>Generated by <code>web/eval-dashboard/render.py</code> · reports live in <code>data/</code></footer>
</body></html>"""


# ---------------------------------------------------------------------------
# per-run page
# ---------------------------------------------------------------------------

def kpi(label: str, value: str, sub: str, pct: int | None, tone: str) -> str:
    bar = f'<div class="bar"><i style="width:{max(3, pct)}%"></i></div>' if pct is not None else ""
    return (f'<div class="card kpi {tone}"><div class="v">{esc(value)}</div>'
            f'<div class="l">{esc(label)}</div><div class="s">{esc(sub)}</div>{bar}</div>')


def chips(ids: list, cls: str) -> str:
    if not ids:
        return '<span class="muted">—</span>'
    return "".join(f'<span class="chip {cls}">{esc(i)}</span>' for i in ids)


def render_run(report: dict, page_name: str) -> str:
    run = report.get("run", {})
    ev = report.get("eval", {})
    counts = ev.get("counts", {})
    traps = report.get("traps", [])
    arts = report.get("artifacts", [])

    suite = run.get("suite", "discovery")
    fixture = run.get("fixture", "run")
    total = counts.get("matched", 0) + counts.get("missing", 0)
    pct = round(100 * counts.get("matched", 0) / total) if total else 0
    traps_ok = sum(1 for t in traps if t.get("passed"))
    arts_ok = sum(1 for a in arts if not a.get("error"))
    t_pct = round(100 * traps_ok / len(traps)) if traps else 0
    a_pct = round(100 * arts_ok / len(arts)) if arts else 0

    def tone(p: int) -> str:
        return "good" if p >= 80 else ("warn" if p >= 40 else "bad")

    cards = "".join([
        kpi("golden match", f"{pct}%", f"{counts.get('matched', 0)} of {total} structural items",
            pct, tone(pct)),
        kpi("traps dodged", f"{traps_ok}/{len(traps)}", "behavioural checks", t_pct, tone(t_pct)),
        kpi("clean ingestions", f"{arts_ok}/{len(arts)}", "artifacts through the pipeline",
            a_pct, tone(a_pct)),
        kpi("hallucinated", str(counts.get("extra", 0)), "produced, not in golden", None,
            "good" if not counts.get("extra") else "warn"),
        kpi("changed", str(counts.get("changed", 0)), "matched id, wrong attributes", None,
            "good" if not counts.get("changed") else "warn"),
    ])

    section_rows = "".join(
        f"<tr><td><b>{esc(s['section'])}</b></td><td class='num'>{s['matched']}</td>"
        f"<td>{chips(s['missing'], 'miss')}</td><td>{chips(s['extra'], 'extra')}</td>"
        f"<td>{chips(s['changed'], 'chg')}</td></tr>"
        for s in ev.get("sections", []))

    trap_items = "".join(
        f'<div class="check {"ok" if t["passed"] else "bad"}">'
        f'<div class="ico">{"✓" if t["passed"] else "✕"}</div>'
        f'<div><b>{esc(t["name"])}</b><div class="muted">{esc(t.get("detail", ""))}</div></div></div>'
        for t in traps)

    art_rows = ""
    for a in arts:
        stages = "".join(
            f'<span class="stage {s["status"]}" title="{html.escape(s.get("detail", ""), quote=True)}">'
            f'{esc(s["name"])}</span>' for s in a.get("stages", []))
        err = f'<div class="err">{esc(a["error"])}</div>' if a.get("error") else ""
        art_rows += (
            f"<tr><td><b>{esc(a['artifact'])}</b>"
            f"<div class='muted'>{esc(a['kind'])} · {a.get('seconds', '?')}s</div>{err}</td>"
            f"<td class='num'>{a.get('extracted', 0)}</td>"
            f"<td class='num'>{a.get('requirements_added', 0)}</td>"
            f"<td class='num'>{a.get('contradictions_open_questions', 0)}</td>"
            f"<td class='num'>{a.get('decisions_proposed', 0)}</td><td>{stages}</td></tr>")

    pc = report.get("produced_counts", {})
    produced = " · ".join(f"{k.replace('_', ' ')} <b>{v}</b>" for k, v in pc.items())
    verdict = ('<span class="badge hero-badge">✓ GOLDEN MATCH</span>' if ev.get("ok")
               else '<span class="badge hero-badge">△ DIVERGES FROM GOLDEN</span>')

    hero = (f"<h1>{esc(fixture.title())} — {esc(suite)} run scorecard{verdict}</h1>"
            f"<div class='sub'>backend {esc(run.get('backend'))} · "
            f"{esc(run.get('started_at'))} → {esc(run.get('finished_at'))} · "
            f"produced: {produced}</div>")

    body = f"""
  <div class="cards">{cards}</div>
  <h2>Golden diff by section<span class="note">ids are labels — matching is structural (evals/catalog_diff.py)</span></h2>
  <div class="panel"><table>
    <tr><th>section</th><th>matched</th><th>missing — in golden, not produced</th><th>extra — hallucinated</th><th>changed</th></tr>
    {section_rows}</table></div>
  <h2>Behavioural traps<span class="note">the checks a golden diff can't express</span></h2>
  <div class="panel">{trap_items}</div>
  <h2>Ingestion timeline</h2>
  <div class="panel"><table>
    <tr><th>artifact</th><th>extracted</th><th>stories +</th><th>OQs +</th><th>decisions</th><th>stages</th></tr>
    {art_rows}</table></div>"""

    return shell(f"{fixture} · eval scorecard",
                 f'<a href="index.html">runs</a> · {esc(page_name)}', hero, body)


# ---------------------------------------------------------------------------
# runs index
# ---------------------------------------------------------------------------

def render_index(entries: list[tuple[str, dict]]) -> str:
    cards = ""
    for page, report in sorted(entries, key=lambda e: e[1].get("run", {}).get("started_at", ""),
                               reverse=True):
        run = report.get("run", {})
        ev = report.get("eval", {})
        counts = ev.get("counts", {})
        traps = report.get("traps", [])
        total = counts.get("matched", 0) + counts.get("missing", 0)
        pct = round(100 * counts.get("matched", 0) / total) if total else 0
        traps_ok = sum(1 for t in traps if t.get("passed"))
        badge = ('<span class="badge ok">golden match</span>' if ev.get("ok")
                 else '<span class="badge bad">diverges</span>')
        cards += f"""
  <a class="card runcard" href="{page}">
    <div style="display:flex;justify-content:space-between;align-items:center">
      <b style="font-size:16px">{esc(run.get('fixture', page))}</b>{badge}</div>
    <div class="muted" style="margin:6px 0 10px">{esc(run.get('suite', 'discovery'))} ·
      {esc(run.get('backend'))} · {esc(run.get('started_at', ''))[:10]}</div>
    <div class="bar"><i style="width:{max(3, pct)}%"></i></div>
    <div class="muted" style="margin-top:8px">{pct}% golden match ·
      {traps_ok}/{len(traps)} traps dodged</div>
  </a>"""
    hero = ("<h1>Agent run scorecards</h1>"
            "<div class='sub'>every end-to-end eval run, scored against its golden fixture</div>")
    return shell("Eval dashboard", "eval dashboard", hero,
                 f'<div class="cards" style="grid-template-columns:repeat(auto-fill,minmax(300px,1fr))">{cards}</div>')


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("reports", nargs="*", help="run-report.json paths (default: data/*.json)")
    args = ap.parse_args()
    paths = ([Path(p) for p in args.reports]
             or sorted((HERE / "data").glob("*.json")))
    if not paths:
        print("no reports found")
        return 1
    entries = []
    for p in paths:
        report = json.loads(p.read_text())
        page = f"run-{p.stem}.html"
        (HERE / page).write_text(render_run(report, page))
        entries.append((page, report))
        print(f"rendered {page}")
    (HERE / "index.html").write_text(render_index(entries))
    print("rendered index.html")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
