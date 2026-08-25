#!/usr/bin/env python3
"""Build the operational console — ONE entry point, everything connected.

    python web/build.py

Two phases, deliberately separated so a hosted service can replace phase 2
later without touching phase 1:

1. **collect** — aggregate every source of truth into ONE operational data
   model, written to ``web/data/site-data.json``. This JSON is the contract:
   engagements (live catalogue + health), runs (scores + stage stats),
   platform KPIs (run outcomes / catalogue health / agent health) and the
   needs-a-human queue. A future hosted app consumes exactly this.
2. **render** — static pages from the collected model only:

    index.html                      Overview: what this is + operational KPIs
    engagements/…                   per-engagement hub — LIVE catalogue first
    runs/…                          run scorecards + index
    conversations/…                 what the agents actually said, per run
    platform/index.html             docs (authored page, shared topbar)

Sources: ``examples/engagements/<name>/`` (fixtures + goldens),
``web/data/runs/<run-id>/`` (report.json + produced-catalog.yaml) and
``web/data/traces/<run-id>/conversation.json`` (compiled agent transcripts —
see ``web/transcript.py``).
Theme: ``web/brand/theme.css``; shell: ``web/shared/site.css``.
"""

from __future__ import annotations

import html
import importlib.util
import re
import json
import sys
from pathlib import Path

import yaml

WEB = Path(__file__).resolve().parent
REPO = WEB.parent
ENGAGEMENTS_SRC = REPO / "examples" / "engagements"
RUNS_SRC = WEB / "data" / "runs"

_spec = importlib.util.spec_from_file_location(
    "catalog_explorer_render", WEB / "catalog-explorer" / "render.py")
_explorer = importlib.util.module_from_spec(_spec)
sys.modules["catalog_explorer_render"] = _explorer
_spec.loader.exec_module(_explorer)

sys.path.insert(0, str(WEB))
import conversation_view  # noqa: E402  (path set above)

ITEM_SECTIONS = ["use_cases", "user_stories", "sources", "data_quality_findings",
                 "silver_entities", "dimensions", "nfrs"]


def esc(s) -> str:
    return html.escape("" if s is None else str(s), quote=False)


# ===========================================================================
# PHASE 1 — collect: sources → site-data.json (the future-service contract)
# ===========================================================================

def catalogue_health(cat: dict) -> dict:
    """Operational health metrics for one catalogue dict."""
    items: list[dict] = []
    for sec in ITEM_SECTIONS:
        items.extend(cat.get(sec) or [])
    for f in cat.get("facts") or []:
        items.extend(f.get("metrics") or [])
    statuses = [i.get("status") for i in items if isinstance(i, dict)]
    cited = sum(1 for i in items if isinstance(i, dict) and i.get("source"))
    oqs = cat.get("open_questions") or []
    decisions = cat.get("decision_log_index") or []
    return {
        "items_total": len(items),
        "funnel": {
            "draft": statuses.count("draft"),
            "confirmed": statuses.count("confirmed"),
            "approved": statuses.count("approved"),
        },
        "citation_coverage_pct": round(100 * cited / len(items)) if items else 0,
        "open_questions_open": sum(1 for q in oqs if q.get("status") == "open"),
        "decisions_proposed": sum(1 for d in decisions if d.get("status") == "proposed"),
        "counts": {
            "use cases": len(cat.get("use_cases") or []),
            "stories": len(cat.get("user_stories") or []),
            "sources": len(cat.get("sources") or []),
            "DQ": len(cat.get("data_quality_findings") or []),
            "decisions": len(decisions),
            "open questions": len(oqs),
        },
    }


def needs_human(cat: dict, engagement: str) -> list[dict]:
    """The queue: things only a person can move forward."""
    queue = []
    for q in cat.get("open_questions") or []:
        if q.get("status") == "open":
            queue.append({"engagement": engagement, "kind": "open question",
                          "id": q.get("id"), "text": q.get("question", "")})
    for d in cat.get("decision_log_index") or []:
        if d.get("status") == "proposed":
            queue.append({"engagement": engagement, "kind": "decision to approve",
                          "id": d.get("id"), "text": d.get("title", "")})
    for f in cat.get("data_quality_findings") or []:
        if f.get("status") == "open" and f.get("severity") in ("high", "critical"):
            queue.append({"engagement": engagement, "kind": "high-severity DQ",
                          "id": f.get("id"), "text": f.get("issue", "")})
    return queue


def run_scores(report: dict) -> dict:
    stage = report.get("run", {}).get("stage", "discovery")
    if stage == "build":
        tables = report.get("tables", [])
        matched = sum(1 for t in tables if t.get("match"))
        return {
            "stage": stage,
            "pct": round(100 * matched / max(1, len(tables))),
            "total": len(tables), "counts": {"matched": matched},
            "ok": matched == len(tables) and bool(tables),
            "traps_ok": 0, "traps": 0,
            "arts_ok": matched, "arts": len(tables),
        }
    if stage == "modelling":
        dq = report.get("dq_eval", {})
        stages = report.get("stages", [])
        last_mapper = next((s for s in reversed(stages) if s["stage"] == "mapper"), {})
        out = (last_mapper.get("output") or {})
        return {
            "stage": stage,
            "pct": round(100 * dq.get("found", 0) / max(1, dq.get("planted_total", 1))),
            "total": dq.get("planted_total", 0), "counts": {},
            "ok": bool(report.get("mapping_files_written"))
                  and not out.get("keys_unresolved", 1),
            "traps_ok": 0, "traps": 0,
            "arts_ok": sum(1 for s in stages if s.get("success")), "arts": len(stages),
            "keys_verified": out.get("keys_verified", 0),
            "keys_unresolved": out.get("keys_unresolved", 0),
            "mapping_files": report.get("mapping_files_written", 0),
        }
    ev = report.get("eval", {})
    c = ev.get("counts", {})
    traps = report.get("traps", [])
    arts = report.get("artifacts", [])
    total = c.get("matched", 0) + c.get("missing", 0)
    return {
        "stage": stage,
        "pct": round(100 * c.get("matched", 0) / total) if total else 0,
        "total": total, "counts": c, "ok": bool(ev.get("ok")),
        "traps_ok": sum(1 for t in traps if t.get("passed")), "traps": len(traps),
        "arts_ok": sum(1 for a in arts if not a.get("error")), "arts": len(arts),
    }


def collect() -> dict:
    # runs
    runs = []
    if RUNS_SRC.exists():
        for d in sorted(RUNS_SRC.iterdir()):
            rep = d / "report.json"
            if not rep.exists():
                continue
            report = json.loads(rep.read_text())
            runs.append({
                "id": d.name, "report": report, "scores": run_scores(report),
                "produced_path": str(d / "produced-catalog.yaml")
                if (d / "produced-catalog.yaml").exists() else None,
            })
    runs.sort(key=lambda r: r["report"].get("run", {}).get("started_at", ""),
              reverse=True)

    # engagements — LIVE catalogue = latest produced from a run, else reference
    engagements: dict[str, dict] = {}
    for d in sorted(p for p in ENGAGEMENTS_SRC.iterdir() if p.is_dir()):
        golden = d / "expected" / "requirements-catalog.yaml"
        flat = d / "requirements-catalog.yaml"
        ref_path = golden if golden.exists() else (flat if flat.exists() else None)
        if ref_path is None:
            continue
        eng_runs = [r for r in runs
                    if r["report"].get("run", {}).get("fixture") == d.name]
        live_run = next((r for r in eng_runs if r["produced_path"]), None)
        live_path = Path(live_run["produced_path"]) if live_run else ref_path
        live_cat = yaml.safe_load(live_path.read_text())
        meta = yaml.safe_load(ref_path.read_text()).get("frontmatter", {}) \
            .get("engagement", {})
        engagements[d.name] = {
            "name": d.name,
            "client": meta.get("client", d.name.title()),
            "project": meta.get("project", ""),
            "live_path": str(live_path),
            "live_is_agent_output": live_run is not None,
            "live_run_id": live_run["id"] if live_run else None,
            "golden_path": str(ref_path),
            "has_golden": golden.exists(),
            "phase": (live_cat.get("frontmatter") or {}).get("phase"),
            "health": catalogue_health(live_cat),
            "needs_human": needs_human(live_cat, d.name),
            "runs": [r["id"] for r in eng_runs],
        }

    # agent / stage health across all runs
    stage_stats: dict[str, dict] = {}
    kind_secs: dict[str, list] = {}
    for r in runs:
        for a in r["report"].get("artifacts", []):
            kind_secs.setdefault(a.get("kind", "?"), []).append(a.get("seconds", 0))
            for s in a.get("stages", []):
                st = stage_stats.setdefault(s["name"], {"ok": 0, "failed": 0, "skipped": 0})
                st[s["status"]] = st.get(s["status"], 0) + 1
    agent_health = [
        {"stage": name, **st,
         "success_pct": round(100 * st["ok"] / max(1, st["ok"] + st["failed"]))}
        for name, st in stage_stats.items()]
    ingest_speed = {k: round(sum(v) / len(v), 1) for k, v in kind_secs.items() if v}

    queue = [q for e in engagements.values() for q in e["needs_human"]]
    site = {
        "engagements": engagements,
        "runs": [{"id": r["id"], "scores": r["scores"],
                  "run": r["report"].get("run", {}),
                  "produced": bool(r["produced_path"])} for r in runs],
        "kpis": {
            "runs_total": len(runs),
            "avg_golden_match_pct": round(sum(r["scores"]["pct"] for r in runs)
                                          / len(runs)) if runs else 0,
            "traps_pass_pct": round(100 * sum(r["scores"]["traps_ok"] for r in runs)
                                    / max(1, sum(r["scores"]["traps"] for r in runs))),
            "items_under_management": sum(e["health"]["items_total"]
                                          for e in engagements.values()),
            "citation_coverage_pct": round(
                sum(e["health"]["citation_coverage_pct"] for e in engagements.values())
                / max(1, len(engagements))),
            "needs_human_total": len(queue),
        },
        "agent_health": sorted(agent_health, key=lambda x: x["success_pct"]),
        "ingest_speed_s": ingest_speed,
        "needs_human": queue,
    }
    (WEB / "data" / "site-data.json").write_text(json.dumps(site, indent=2))
    # keep full reports handy for the run-page renderer
    site["_reports"] = {r["id"]: r["report"] for r in runs}
    site["_produced"] = {r["id"]: r["produced_path"] for r in runs}
    return site


# ===========================================================================
# PHASE 2 — render: site-data → static pages
# ===========================================================================

def topbar(prefix: str, active: str) -> str:
    def item(label, href, key):
        cls = ' class="on"' if key == active else ""
        return f'<a href="{prefix}{href}"{cls}>{label}</a>'
    return (f'<div class="site-topbar"><a href="{prefix}index.html">'
            f'<img src="{prefix}brand/logo.svg" alt="home"></a><nav>'
            + item("Overview", "index.html", "overview")
            + item("Engagements", "engagements/index.html", "engagements")
            + item("Runs", "runs/index.html", "runs")
            + item("Conversations", "conversations/index.html", "conversations")
            + item("Docs", "platform/index.html", "docs")
            + "</nav></div>")


def shell(*, title, prefix, active, hero, body, crumbs="") -> str:
    return f"""<!doctype html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>{esc(title)}</title>
<link rel="icon" href="{prefix}brand/favicon.svg">
<link rel="stylesheet" href="{prefix}brand/theme.css">
<link rel="stylesheet" href="{prefix}shared/site.css">
<style>body{{margin:0;background:var(--bg);color:var(--ink)}}
a{{color:var(--accent);text-decoration:none}} a:hover{{text-decoration:underline}}</style>
</head><body>
{topbar(prefix, active)}
<div class="site-hero"><div class="wrap">{crumbs}{hero}</div></div>
<main class="site-main">{body}</main>
<footer class="site-footer">Operational console · generated by <code>web/build.py</code>
· data contract: <code>web/data/site-data.json</code></footer>
</body></html>"""


def kpi(label, value, sub, pct, tone_cls) -> str:
    bar = f'<div class="bar"><i style="width:{max(3, pct)}%"></i></div>' if pct is not None else ""
    return (f'<div class="scard kpi {tone_cls}"><div class="v">{esc(value)}</div>'
            f'<div class="l">{esc(label)}</div><div class="s">{esc(sub)}</div>{bar}</div>')


def tone(p) -> str:
    return "good" if p >= 80 else ("warn" if p >= 40 else "bad")


def chips(ids, cls) -> str:
    if not ids:
        return '<span class="muted">—</span>'
    return "".join(f'<span class="chip {cls}">{esc(i)}</span>' for i in ids)


def funnel_html(f: dict) -> str:
    total = max(1, sum(f.values()))
    seg = "".join(
        f'<i style="width:{100 * v / total:.0f}%;background:{c}" title="{k}: {v}"></i>'
        for (k, v), c in zip(f.items(), ("#94A3B8", "#818CF8", "#059669")) if v)
    return (f'<div class="bar" style="display:flex">{seg}</div>'
            f'<div class="muted" style="margin-top:6px">draft {f["draft"]} · '
            f'confirmed {f["confirmed"]} · approved {f["approved"]}</div>')


def queue_panel(queue: list[dict], prefix: str, limit=8) -> str:
    if not queue:
        return '<div class="panel"><div class="check ok"><div class="ico">✓</div>' \
               '<div><b>Queue clear</b><div class="muted">nothing waiting on a human</div></div></div></div>'
    rows = "".join(
        f'<tr><td><span class="chip chg">{esc(q["kind"])}</span></td>'
        f'<td><b>{esc(q["id"])}</b> {esc(q["text"][:110])}</td>'
        f'<td><a href="{prefix}engagements/{q["engagement"]}/index.html">{esc(q["engagement"])}</a></td></tr>'
        for q in queue[:limit])
    more = (f'<div class="muted" style="padding:10px 16px">+ {len(queue) - limit} more</div>'
            if len(queue) > limit else "")
    return f'<div class="panel"><table><tr><th>type</th><th>item</th><th>engagement</th></tr>{rows}</table>{more}</div>'


SUITES = [
    ("discovery", "Discovery", "transcripts, emails, questionnaire → cited requirements catalogue + decision log"),
    ("modelling", "Modelling", "catalogue + source profiling → dimensional design + source-to-target mapping"),
    ("build", "Build", "mapping → built, tested Fabric table → pull request"),
]


def md_to_html(md: str) -> str:
    """Minimal markdown → HTML for the repo READMEs (headings, fenced code,
    tables, lists, links, bold/italic/inline code). No deps, no surprises —
    anything unrecognised passes through as a paragraph."""
    out, in_code, in_list, table = [], False, False, []

    def inline(s: str) -> str:
        # status emojis in repo READMEs become badges; other pictograms are
        # stripped — the site uses SVG icons only (see shared/icons.py)
        s = (s.replace("\u2705", '<span class="badge ok">live</span>')
              .replace("\U0001F7E1", '<span class="badge" style="background:#fffbeb;color:var(--warn)">in progress</span>')
              .replace("\U0001F534", '<span class="badge bad">blocked</span>'))
        s = re.sub("[\U0001F000-\U0001FAFF\u2600-\u26FF\uFE0F]", "", s)
        s = esc(s)
        s = re.sub(r"`([^`]+)`", r"<code>\1</code>", s)
        s = re.sub(r"\*\*([^*]+)\*\*", r"<b>\1</b>", s)
        s = re.sub(r"(?<!\*)\*([^*]+)\*(?!\*)", r"<i>\1</i>", s)
        def link(m):
            label, href = m.group(1), m.group(2)
            # repo-relative links don't exist on the site — keep the label only
            if not href.startswith("http"):
                return f"<code>{label}</code>"
            return f'<a href="{href}">{label}</a>'
        s = re.sub(r"\[([^\]]+)\]\(([^)]+)\)", link, s)
        return s

    def flush_table():
        if not table:
            return
        head = "".join(f"<th>{inline(c)}</th>" for c in table[0])
        rows = "".join("<tr>" + "".join(f"<td>{inline(c)}</td>" for c in r) + "</tr>"
                       for r in table[2:] if r)
        out.append(f'<div class="panel" style="margin:14px 0"><table>'
                   f"<tr>{head}</tr>{rows}</table></div>")
        table.clear()

    for line in md.splitlines():
        if line.strip().startswith("```"):
            flush_table()
            out.append("</code></pre>" if in_code else
                       '<pre style="background:#0f172a;color:#e2e8f0;border-radius:12px;'
                       'padding:16px 18px;overflow-x:auto;font-size:12.5px;line-height:1.5">'
                       "<code>")
            in_code = not in_code
            continue
        if in_code:
            out.append(esc(line))
            continue
        if line.startswith("|"):
            table.append([c.strip() for c in line.strip("|").split("|")])
            continue
        flush_table()
        m = re.match(r"^(#{1,4}) (.*)", line)
        if m:
            lvl = min(len(m.group(1)) + 1, 4)  # h1 in md -> h2 on page
            out.append(f"<h{lvl}>{inline(m.group(2))}</h{lvl}>")
            continue
        if re.match(r"^\s*[-*] ", line):
            if not in_list:
                out.append("<ul>")
                in_list = True
            out.append(f"<li>{inline(re.sub(r'^\s*[-*] ', '', line))}</li>")
            continue
        if in_list and not line.strip():
            out.append("</ul>")
            in_list = False
        if line.strip():
            out.append(f"<p>{inline(line)}</p>")
    if in_list:
        out.append("</ul>")
    if in_code:
        out.append("</code></pre>")
    flush_table()
    return "\n".join(out)


def pipeline_strip(prefix: str, active: str | None = None, phase: str | None = None) -> str:
    """The spine: DISCOVERY → MODELLING → BUILD, linking to the docs pages.
    `phase` (catalogue frontmatter) highlights where an engagement sits."""
    phase_suite = {"use_case": "discovery", "data_custodians": "discovery",
                   "sources_quality": "discovery", "design_refinement": "modelling",
                   "locked": "build"}.get(phase or "", active)
    segs = []
    for key, label, _blurb in SUITES:
        on = key == phase_suite
        style = ("background:var(--accent-soft);color:var(--accent);border-color:var(--accent)"
                 if on else "color:var(--slate)")
        segs.append(f'<a href="{prefix}platform/{key}.html" style="text-decoration:none;'
                    f'border:1px solid var(--line);border-radius:10px;padding:6px 14px;'
                    f'font-size:12.5px;font-weight:700;letter-spacing:.05em;{style}">'
                    f"{label.upper()}</a>")
    arrow = '<span style="color:var(--faint)">→</span>'
    return ('<div style="display:flex;gap:10px;align-items:center;margin:18px 0 0">'
            + arrow.join(segs) + "</div>")


def build_docs(site: dict) -> None:
    """Docs = generated hub + one page per suite, from the repo's own READMEs
    (single source of truth — they cannot drift from the code), plus the
    authored discovery deep-dive."""
    pdir = WEB / "platform"
    pdir.mkdir(exist_ok=True)

    # per-suite pages
    for key, label, blurb in SUITES:
        md = (REPO / "src" / "data_platform_agents" / key / "README.md").read_text()
        crumbs = ('<div class="crumbs" style="color:rgba(255,255,255,.75)">'
                  f'<a style="color:inherit" href="index.html">docs</a> / {key}</div>')
        extra = ""
        if key == "discovery":
            extra = ('<div class="site-cards wide" style="margin-top:24px">'
                     '<a class="scard" href="deep-dive.html"><h3>Discovery deep-dive →</h3>'
                     '<div class="muted">stage-by-stage pipeline, the sub-agents, '
                     'code-enforced guarantees</div></a>'
                     '<a class="scard" href="../engagements/index.html"><h3>See it live →</h3>'
                     '<div class="muted">the catalogues the agents are building</div></a></div>')
        body = f'<div class="scard" style="margin-top:-30px">{md_to_html(md)}</div>{extra}'
        (pdir / f"{key}.html").write_text(
            shell(title=f"{label} — docs", prefix="../", active="docs",
                  hero=f"<h1>{label}</h1><div class='sub'>{esc(blurb)}</div>"
                       + pipeline_strip("../", active=key),
                  body=body, crumbs=crumbs))

    # hub from the top-level README (pipeline story + three-suites table)
    md = (REPO / "README.md").read_text()
    hub_md = md.split("## Package layout")[0]  # story + suites table only
    cards = "".join(
        f'<a class="scard" href="{key}.html"><h3>{label} →</h3>'
        f'<div class="muted">{esc(blurb)}</div></a>'
        for key, label, blurb in SUITES)
    cards += ('<a class="scard" href="deep-dive.html"><h3>Discovery deep-dive →</h3>'
              '<div class="muted">the authored walkthrough: stages, agents, guarantees</div></a>')
    body = (f'<div class="site-cards wide" style="margin-top:-30px">{cards}</div>'
            f'<div class="scard" style="margin-top:24px">{md_to_html(hub_md)}</div>')
    (pdir / "index.html").write_text(
        shell(title="Docs — Data Platform Agents", prefix="../", active="docs",
              hero="<h1>How the platform works</h1>"
                   "<div class='sub'>three agent suites over a shared core, mirroring the "
                   "real engagement pipeline — each consumes the previous suite's artefact</div>"
                   + pipeline_strip("../"),
              body=body))


def build_overview(site: dict) -> None:
    k = site["kpis"]
    cards = "".join([
        kpi("runs scored", str(k["runs_total"]), "end-to-end agent runs", None, ""),
        kpi("avg golden match", f"{k['avg_golden_match_pct']}%",
            "structural accuracy vs golden", k["avg_golden_match_pct"],
            tone(k["avg_golden_match_pct"])),
        kpi("traps passed", f"{k['traps_pass_pct']}%", "behavioural checks",
            k["traps_pass_pct"], tone(k["traps_pass_pct"])),
        kpi("items under management", str(k["items_under_management"]),
            "catalogue items across engagements", None, ""),
        kpi("citation coverage", f"{k['citation_coverage_pct']}%",
            "items backed by a verbatim citation", k["citation_coverage_pct"],
            tone(k["citation_coverage_pct"])),
        kpi("needs a human", str(k["needs_human_total"]),
            "open questions · approvals · high DQ", None,
            "warn" if k["needs_human_total"] else "good"),
    ])

    eng_rows = "".join(
        f'<tr><td><a href="engagements/{name}/index.html"><b>{esc(e["client"])}</b></a>'
        f'<div class="muted">{("agent-built (run " + esc(e["live_run_id"]) + ")") if e["live_is_agent_output"] else "reference catalogue"}</div></td>'
        f'<td class="num">{e["health"]["items_total"]}</td>'
        f'<td style="min-width:180px">{funnel_html(e["health"]["funnel"])}</td>'
        f'<td class="num">{e["health"]["citation_coverage_pct"]}%</td>'
        f'<td class="num">{e["health"]["open_questions_open"]}</td></tr>'
        for name, e in site["engagements"].items())

    agent_rows = "".join(
        f'<tr><td><b>{esc(a["stage"])}</b></td>'
        f'<td class="num">{a["ok"]}</td><td class="num">{a["failed"]}</td>'
        f'<td style="min-width:140px"><div class="bar"><i style="width:{a["success_pct"]}%;'
        f'background:var(--{"good" if a["success_pct"] >= 99 else ("warn" if a["success_pct"] >= 80 else "bad")})"></i></div></td>'
        f'<td class="num">{a["success_pct"]}%</td></tr>'
        for a in site["agent_health"]) or '<tr><td colspan="5" class="muted">no runs yet</td></tr>'
    speed = " · ".join(f"{k_} ≈ {v}s" for k_, v in site["ingest_speed_s"].items())

    run_rows = "".join(
        f'<tr><td><a href="runs/{r["id"]}.html"><b>{esc(r["id"])}</b></a>'
        f'<div class="muted">{esc(r["run"].get("backend"))} · {esc(r["run"].get("started_at", ""))[:16]}</div></td>'
        f'<td class="num">{r["scores"]["pct"]}%</td>'
        f'<td class="num">{r["scores"]["traps_ok"]}/{r["scores"]["traps"]}</td>'
        f'<td>{"<span class=\"badge ok\">golden match</span>" if r["scores"]["ok"] else "<span class=\"badge bad\">diverges</span>"}</td></tr>'
        for r in site["runs"][:6])

    hero = ("<h1>Data Platform Agents — operations</h1>"
            "<div class='sub'>Agents that run a Fabric data-platform engagement end to "
            "end: discovery turns stakeholder conversations into a cited requirements "
            "catalogue, modelling turns the catalogue into a dimensional design, build "
            "ships the tables. This console is where you watch them do it.</div>"
            + pipeline_strip(""))
    body = f"""
  <div class="site-cards">{cards}</div>
  <h2>Needs a human<span class="note">the queue only a person can move</span></h2>
  {queue_panel(site["needs_human"], "")}
  <h2>Catalogues being built<span class="note">live state per engagement</span></h2>
  <div class="panel"><table><tr><th>engagement</th><th>items</th>
    <th>draft → confirmed → approved</th><th>cited</th><th>open Qs</th></tr>{eng_rows}</table></div>
  <h2>Agent health<span class="note">per-stage outcomes across all runs · {speed or "no runs yet"}</span></h2>
  <div class="panel"><table><tr><th>stage</th><th>ok</th><th>failed</th><th></th><th>success</th></tr>{agent_rows}</table></div>
  <h2>Recent runs</h2>
  <div class="panel"><table><tr><th>run</th><th>golden match</th><th>traps</th><th>verdict</th></tr>{run_rows}</table></div>"""
    (WEB / "index.html").write_text(
        shell(title="Data Platform Agents — operations", prefix="", active="overview",
              hero=hero, body=body))


def build_engagements(site: dict) -> None:
    for name, e in site["engagements"].items():
        out = WEB / "engagements" / name
        out.mkdir(parents=True, exist_ok=True)
        tb = topbar("../../", "engagements")

        # LIVE catalogue (primary view)
        _explorer.render(e["live_path"], out_path=str(out / "live.html"),
                         asset_prefix="../../brand", topbar=tb,
                         back_href="index.html", back_label="← engagement hub")
        # golden/reference (secondary)
        if e["has_golden"]:
            _explorer.render(e["golden_path"], out_path=str(out / "golden.html"),
                             asset_prefix="../../brand", topbar=tb,
                             back_href="index.html", back_label="← engagement hub")

        h = e["health"]
        live_tag = (f"agent-built · run {e['live_run_id']}" if e["live_is_agent_output"]
                    else "reference catalogue (no agent runs yet)")
        cards = (
            f'<a class="scard" href="live.html"><h3>Live catalogue →</h3>'
            f'<div class="muted">{live_tag}</div>'
            f'<div class="muted" style="margin-top:8px">'
            + " · ".join(f"{v} {k_}" for k_, v in h["counts"].items()) + "</div></a>")
        if e["has_golden"]:
            cards += ('<a class="scard" href="golden.html"><h3>Golden reference →</h3>'
                      '<div class="muted">what a perfect run should produce — the eval target</div></a>')

        run_rows = "".join(
            f'<tr><td><a href="../../runs/{rid}.html"><b>{esc(rid)}</b></a></td>'
            f'<td class="num">{next(r["scores"]["pct"] for r in site["runs"] if r["id"] == rid)}%</td>'
            f'<td class="num">{next(r["scores"]["traps_ok"] for r in site["runs"] if r["id"] == rid)}'
            f'/{next(r["scores"]["traps"] for r in site["runs"] if r["id"] == rid)}</td></tr>'
            for rid in e["runs"]) or \
            '<tr><td colspan="3" class="muted">no runs yet</td></tr>'

        hero = (f"<h1>{esc(e['client'])}</h1>"
                f"<div class='sub'>{esc(e['project'])}</div>"
                + pipeline_strip("../../", phase=e.get("phase")))
        crumbs = ('<div class="crumbs" style="color:rgba(255,255,255,.75)">'
                  f'<a style="color:inherit" href="../index.html">engagements</a> / {esc(name)}</div>')
        body = f"""
  <div class="site-cards wide" style="margin-top:-30px">{cards}</div>
  <h2>Catalogue health</h2>
  <div class="site-cards" style="margin-top:0">
    {kpi("items", str(h["items_total"]), "in the live catalogue", None, "")}
    {kpi("cited", f'{h["citation_coverage_pct"]}%', "items with verbatim citations",
         h["citation_coverage_pct"], tone(h["citation_coverage_pct"]))}
    {kpi("open questions", str(h["open_questions_open"]), "awaiting a human", None,
         "warn" if h["open_questions_open"] else "good")}
  </div>
  <div class="scard" style="margin-top:16px"><b>Approval funnel</b>{funnel_html(h["funnel"])}</div>
  <h2>Needs a human</h2>
  {queue_panel(e["needs_human"], "../../")}
  <h2>Runs on this engagement</h2>
  <div class="panel"><table><tr><th>run</th><th>golden match</th><th>traps</th></tr>{run_rows}</table></div>"""
        (out / "index.html").write_text(
            shell(title=e["client"], prefix="../../", active="engagements",
                  hero=hero, body=body, crumbs=crumbs))

    cards = "".join(
        f'<a class="scard" href="{name}/index.html"><h3>{esc(e["client"])}</h3>'
        f'<div class="muted">{esc(e["project"])}</div>'
        f'<div style="margin-top:12px">{funnel_html(e["health"]["funnel"])}</div>'
        f'<div class="muted" style="margin-top:8px">{e["health"]["items_total"]} items · '
        f'{len(e["runs"])} run(s) · {e["health"]["open_questions_open"]} open Q(s)</div></a>'
        for name, e in site["engagements"].items())
    hero = ("<h1>Engagements</h1><div class='sub'>each engagement's catalogue as the "
            "agents are building it — health, queue, and every scored run</div>")
    (WEB / "engagements" / "index.html").write_text(
        shell(title="Engagements", prefix="../", active="engagements", hero=hero,
              body=f'<div class="site-cards wide" style="margin-top:-30px">{cards}</div>'))


def _build_modelling_scorecard(r: dict, report: dict, fixture: str) -> None:
    s = r["scores"]
    dq = report.get("dq_eval", {})
    cards = "".join([
        kpi("planted DQ found", f"{dq.get('found', 0)}/{dq.get('planted_total', 0)}",
            "profiler vs planted ground truth", s["pct"], tone(s["pct"])),
        kpi("join keys verified", str(s.get("keys_verified", 0)),
            "deterministic schema check + LLM overlay", None,
            "good" if not s.get("keys_unresolved") else "warn"),
        kpi("keys unresolved", str(s.get("keys_unresolved", 0)), "after judgement overlay",
            None, "good" if not s.get("keys_unresolved") else "bad"),
        kpi("mapping files", str(s.get("mapping_files", 0)), "silver + gold docs rendered",
            None, "good" if s.get("mapping_files") else "bad"),
    ])
    dq_rows = "".join(
        f"<tr><td><b>{esc(k)}</b></td><td>{esc(v) if v else '—'}</td>"
        f"<td>{'✓ found' if v else '✕ missed'}</td></tr>"
        for k, v in (dq.get("matches") or {}).items())
    stage_rows = "".join(
        f"<tr><td><b>{esc(x['stage'])}</b></td>"
        f"<td>{'ok' if x.get('success') else esc(x.get('error') or 'failed')}</td>"
        f"<td class='num'>{x.get('seconds', '?')}s</td>"
        f"<td class='muted'>{esc(str(x.get('output') or ''))[:220]}</td></tr>"
        for x in report.get("stages", []))
    src_map = report.get("source_mapping") or {}
    unprofiled = report.get("unprofiled_source_systems") or []
    src_note = (esc(str(src_map)) if src_map
                else "NO catalogue sources mapped — nothing was profiled")
    if unprofiled:
        src_note += f" · never profiled: {esc(str(unprofiled))}"
    verdict = ('<span class="badge">✓ MAPPINGS RENDERED</span>' if s["ok"]
               else '<span class="badge">△ INCOMPLETE</span>')
    hero = (f"<h1>{esc(fixture.title())} modelling scorecard{verdict}</h1>"
            f"<div class='sub'>modelling · backend {esc(r['run'].get('backend'))} · "
            f"judgement overlays {'on' if report['run'].get('judgement_overlays') else 'off'} · "
            f"catalog: {esc(Path(report['run'].get('catalog', '')).name)} · "
            f"{esc(r['run'].get('started_at'))}</div>")
    crumbs = ('<div class="crumbs" style="color:rgba(255,255,255,.75)">'
              f'<a style="color:inherit" href="index.html">runs</a> / {esc(r["id"])}</div>')
    body = f"""
  <div class="site-cards">{cards}</div>
  <h2>Source mapping<span class="note">catalogue source → fixture source system</span></h2>
  <div class="panel" style="padding:14px 18px">{src_note}</div>
  <h2>Planted data-quality issues<span class="note">fixture ground truth vs profiler findings</span></h2>
  <div class="panel"><table><tr><th>planted</th><th>matched finding</th><th></th></tr>{dq_rows}</table></div>
  <h2>Agent stages</h2>
  <div class="panel"><table><tr><th>stage</th><th>status</th><th>time</th><th>output</th></tr>{stage_rows}</table></div>"""
    (WEB / "runs" / f"{r['id']}.html").write_text(
        shell(title=f"{fixture} · {r['id']}", prefix="../", active="runs",
              hero=hero, body=body, crumbs=crumbs))


def _build_build_scorecard(r: dict, report: dict, fixture: str) -> None:
    s = r["scores"]
    tables = report.get("tables", [])
    cards = "".join([
        kpi("tables built + verified", f"{s['counts'].get('matched', 0)}/{s['total']}",
            "row counts vs fixture ground truth", s["pct"], tone(s["pct"])),
        kpi("silver", str(sum(1 for t in tables if t['layer'] == 'silver')),
            "cleansed source-aligned tables", None, "good"),
        kpi("gold", str(sum(1 for t in tables if t['layer'] == 'gold')),
            "dimensions + facts (star schema)", None, "good"),
        kpi("PR", "1", esc(report.get("summary", {}).get("pr", "")), None, "good"),
    ])
    rows = "".join(
        f"<tr><td><b>{esc(t['layer'])}.{esc(t['table'])}</b></td>"
        f"<td class='num'>{t['rows']:,}</td><td class='num'>{t['expected']:,}</td>"
        f"<td>{'✓' if t['match'] else '✕'}</td>"
        f"<td class='muted'>{esc(t.get('path', ''))}</td></tr>"
        for t in tables)
    verdict = ('<span class="badge">✓ STAR SCHEMA VERIFIED</span>' if s["ok"]
               else '<span class="badge">△ INCOMPLETE</span>')
    hero = (f"<h1>{esc(fixture.title())} build scorecard{verdict}</h1>"
            f"<div class='sub'>build · {esc(report['run'].get('workspaces', ''))} · "
            f"{esc(r['run'].get('started_at'))} → {esc(report['run'].get('finished_at'))}</div>")
    crumbs = ('<div class="crumbs" style="color:rgba(255,255,255,.75)">'
              f'<a style="color:inherit" href="index.html">runs</a> / {esc(r["id"])}</div>')
    body = f"""
  <div class="site-cards">{cards}</div>
  <h2>Tables<span class="note">every table SELECT-verified over the SQL endpoint ·
  path = llm (full MappingParser→ConfigGenerator chain) or from-yaml (engineer-authored)</span></h2>
  <div class="panel"><table><tr><th>table</th><th>rows</th><th>expected</th><th></th>
  <th>build path</th></tr>{rows}</table></div>"""
    (WEB / "runs" / f"{r['id']}.html").write_text(
        shell(title=f"{fixture} · {r['id']}", prefix="../", active="runs",
              hero=hero, body=body, crumbs=crumbs))


def conversation_card(run_id: str, prefix: str = "../") -> str:
    """Link a run to its agent transcript, when one was captured."""
    if run_id not in conversation_view.available():
        return ""
    return (f'<a class="scard" href="{prefix}conversations/{run_id}.html">'
            '<h3>Agent conversation →</h3><div class="muted">every prompt and reply, '
            'in workflow order</div></a>')


def build_runs(site: dict) -> None:
    (WEB / "runs").mkdir(exist_ok=True)
    for r in site["runs"]:
        report = site["_reports"][r["id"]]
        s = r["scores"]
        fixture = r["run"].get("fixture", "run")
        eng = site["engagements"].get(fixture)

        if s.get("stage") == "modelling":
            _build_modelling_scorecard(r, report, fixture)
            continue
        if s.get("stage") == "build":
            _build_build_scorecard(r, report, fixture)
            continue

        links = ""
        if eng:
            links += (f'<a class="scard" href="../engagements/{fixture}/index.html">'
                      f'<h3>Engagement hub →</h3><div class="muted">{esc(eng["client"])}</div></a>')
            if r["produced"] and eng["live_run_id"] == r["id"]:
                links += (f'<a class="scard" href="../engagements/{fixture}/live.html">'
                          '<h3>Produced catalogue →</h3><div class="muted">this run\'s output '
                          'is the current live catalogue</div></a>')
            if eng["has_golden"]:
                links += (f'<a class="scard" href="../engagements/{fixture}/golden.html">'
                          '<h3>Golden reference →</h3><div class="muted">the eval target</div></a>')
        links += conversation_card(r["id"])

        cards = "".join([
            kpi("golden match", f"{s['pct']}%",
                f"{s['counts'].get('matched', 0)} of {s['total']} items", s["pct"], tone(s["pct"])),
            kpi("traps dodged", f"{s['traps_ok']}/{s['traps']}", "behavioural checks",
                round(100 * s["traps_ok"] / max(1, s["traps"])),
                tone(round(100 * s["traps_ok"] / max(1, s["traps"])))),
            kpi("clean ingestions", f"{s['arts_ok']}/{s['arts']}", "artifacts processed",
                round(100 * s["arts_ok"] / max(1, s["arts"])),
                tone(round(100 * s["arts_ok"] / max(1, s["arts"])))),
            kpi("hallucinated", str(s["counts"].get("extra", 0)), "produced, not in golden",
                None, "good" if not s["counts"].get("extra") else "warn"),
        ])
        ev = report.get("eval", {})
        section_rows = "".join(
            f"<tr><td><b>{esc(x['section'])}</b></td><td class='num'>{x['matched']}</td>"
            f"<td>{chips(x['missing'], 'miss')}</td><td>{chips(x['extra'], 'extra')}</td>"
            f"<td>{chips(x['changed'], 'chg')}</td></tr>" for x in ev.get("sections", []))
        trap_items = "".join(
            f'<div class="check {"ok" if t["passed"] else "bad"}">'
            f'<div class="ico">{"✓" if t["passed"] else "✕"}</div>'
            f'<div><b>{esc(t["name"])}</b><div class="muted">{esc(t.get("detail", ""))}</div></div></div>'
            for t in report.get("traps", []))
        art_rows = ""
        for a in report.get("artifacts", []):
            stages = "".join(
                f'<span class="stage {x["status"]}" title="{html.escape(x.get("detail", ""), quote=True)}">'
                f'{esc(x["name"])}</span>' for x in a.get("stages", []))
            err = f'<div class="err">{esc(a["error"])}</div>' if a.get("error") else ""
            art_rows += (f"<tr><td><b>{esc(a['artifact'])}</b>"
                         f"<div class='muted'>{esc(a['kind'])} · {a.get('seconds', '?')}s</div>{err}</td>"
                         f"<td class='num'>{a.get('extracted', 0)}</td>"
                         f"<td class='num'>{a.get('requirements_added', 0)}</td>"
                         f"<td class='num'>{a.get('contradictions_open_questions', 0)}</td>"
                         f"<td class='num'>{a.get('decisions_proposed', 0)}</td><td>{stages}</td></tr>")

        verdict = ('<span class="badge">✓ GOLDEN MATCH</span>' if s["ok"]
                   else '<span class="badge">△ DIVERGES FROM GOLDEN</span>')
        hero = (f"<h1>{esc(fixture.title())} run scorecard{verdict}</h1>"
                f"<div class='sub'>{esc(r['run'].get('suite', 'discovery'))} · backend "
                f"{esc(r['run'].get('backend'))} · {esc(r['run'].get('started_at'))} → "
                f"{esc(r['run'].get('finished_at'))}</div>")
        crumbs = ('<div class="crumbs" style="color:rgba(255,255,255,.75)">'
                  f'<a style="color:inherit" href="index.html">runs</a> / {esc(r["id"])}</div>')
        body = f"""
  <div class="site-cards">{cards}</div>
  <h2>Connected views</h2>
  <div class="site-cards wide" style="margin-top:0">{links}</div>
  <h2>Golden diff by section<span class="note">matching is structural — ids are labels</span></h2>
  <div class="panel"><table><tr><th>section</th><th>matched</th>
    <th>missing — in golden, not produced</th><th>extra</th><th>changed</th></tr>{section_rows}</table></div>
  <h2>Behavioural traps</h2><div class="panel">{trap_items}</div>
  <h2>Ingestion timeline</h2>
  <div class="panel"><table><tr><th>artifact</th><th>extracted</th><th>stories +</th>
    <th>OQs +</th><th>decisions</th><th>stages</th></tr>{art_rows}</table></div>"""
        (WEB / "runs" / f"{r['id']}.html").write_text(
            shell(title=f"{fixture} · {r['id']}", prefix="../", active="runs",
                  hero=hero, body=body, crumbs=crumbs))

    def _card_summary(r: dict) -> str:
        s = r["scores"]
        if s.get("stage") == "modelling":
            return (f'{s["pct"]}% planted DQ found · {s.get("keys_verified", 0)} keys '
                    f'verified · {s.get("mapping_files", 0)} mapping files')
        if s.get("stage") == "build":
            return (f'{s["counts"].get("matched", 0)}/{s["total"]} tables '
                    f'built + count-verified')
        return (f'{s["pct"]}% golden match · '
                f'{s["traps_ok"]}/{s["traps"]} traps dodged')

    def _card_badge(r: dict) -> str:
        s = r["scores"]
        if s.get("stage") == "modelling":
            return ('<span class="badge ok">mappings rendered</span>' if s["ok"]
                    else '<span class="badge bad">incomplete</span>')
        if s.get("stage") == "build":
            return ('<span class="badge ok">star schema verified</span>' if s["ok"]
                    else '<span class="badge bad">incomplete</span>')
        return ('<span class="badge ok">golden match</span>' if s["ok"]
                else '<span class="badge bad">diverges</span>')

    cards = "".join(
        f'<a class="scard" href="{r["id"]}.html">'
        f'<div style="display:flex;justify-content:space-between;align-items:center">'
        f'<h3 style="margin:0">{esc(r["run"].get("fixture", r["id"]))}</h3>'
        f'{_card_badge(r)}</div>'
        f'<div class="muted" style="margin:6px 0 10px">'
        f'{esc(r["scores"].get("stage", r["run"].get("suite", "discovery")))} · '
        f'{esc(r["run"].get("backend"))} · {esc(r["run"].get("started_at", ""))[:10]}</div>'
        f'<div class="bar"><i style="width:{max(3, r["scores"]["pct"])}%"></i></div>'
        f'<div class="muted" style="margin-top:8px">{_card_summary(r)}</div></a>'
        for r in site["runs"])
    hero = ("<h1>Runs</h1><div class='sub'>every end-to-end agent run, scored against "
            "its engagement's golden reference</div>")
    (WEB / "runs" / "index.html").write_text(
        shell(title="Runs", prefix="../", active="runs", hero=hero,
              body=f'<div class="site-cards wide" style="margin-top:-30px">{cards}</div>'))


def main() -> int:
    site = collect()
    build_docs(site)
    build_overview(site)
    build_engagements(site)
    build_runs(site)
    convos = conversation_view.build_conversation_pages(site, shell=shell, esc=esc)
    print(f"site-data.json + pages built: {len(site['engagements'])} engagements, "
          f"{len(site['runs'])} runs, {len(convos)} conversations, "
          f"queue={len(site['needs_human'])}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
