#!/usr/bin/env python3
"""Compile raw LLM traces into a **conversation** the website can show.

    CLAUDE_TRACE_DIR=/tmp/tr python scripts/run_kingsway_discovery_e2e.py ...
    python web/transcript.py /tmp/tr --run-id kingsway-2026-07-24-discovery

Input:  ``<trace-dir>/trace-<pid>.jsonl`` — one line per LLM call, written by
        ``core/backends/trace.py`` and attributed by ``core/trace_context.py``.
Output: ``web/data/traces/<run-id>/conversation.json`` — the render contract.

A raw trace is a pile of prompts. A conversation is that pile, ordered,
attributed, and reduced to what a reader cares about per turn:

    who spoke (agent)  ·  in which workflow stage  ·  about which artifact
    what they were briefed to be (system prompt)
    what they were asked (the last user message)
    what they said back (assistant content + any tool calls)
    what it cost (tokens, latency) and whether it failed

Everything else in the payload — the running message history — is summarised
as a context count, with the full thread kept so the page can expand it.

Deliberately stdlib-only: this runs anywhere ``build.py`` runs, and a trace
file must be compilable on a laptop with no venv.
"""

from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

WEB = Path(__file__).resolve().parent

#: Per-field character cap. Discovery hands the model whole VTT transcripts;
#: without a cap one conversation.json would be tens of MB and the page would
#: stall. The reader gets the head of the text plus an honest marker.
MAX_CHARS = 14_000

# ---------------------------------------------------------------------------
# Agent identity — icon + accent per agent, so the timeline is scannable.
# `key` is a stable slug used for CSS classes and filter state.
# Descriptions come from the agent classes themselves when importable (below),
# so they cannot drift; these are the presentation-only fallbacks.
# ---------------------------------------------------------------------------

AGENTS: dict[str, dict[str, str]] = {
    # discovery
    "DiscoveryExtractor": {
        "suite": "discovery", "icon": "search", "accent": "#4F46E5",
        "blurb": "Pulls cited requirements, decisions and questions out of raw artifacts."},
    "DiscoveryContradictionFinder": {
        "suite": "discovery", "icon": "scales", "accent": "#DB2777",
        "blurb": "Compares the new extraction against the established catalogue."},
    "DiscoveryCatalogMaintainer": {
        "suite": "discovery", "icon": "book", "accent": "#0EA5E9",
        "blurb": "Merges proposals into the requirements catalogue."},
    "DiscoveryDecisionTracker": {
        "suite": "discovery", "icon": "gavel", "accent": "#7C3AED",
        "blurb": "Drafts proposed ADRs and manages their lifecycle."},
    "DiscoveryGapAnalyst": {
        "suite": "discovery", "icon": "question", "accent": "#D97706",
        "blurb": "Finds what's missing for the phase; drafts agenda + follow-ups."},
    "DiscoveryApprovalCapture": {
        "suite": "discovery", "icon": "check", "accent": "#059669",
        "blurb": "Reads approval intent out of client replies."},
    # modelling
    "SourceProfiler": {
        "suite": "modelling", "icon": "chart", "accent": "#0891B2",
        "blurb": "Profiles source tables — nulls, keys, cardinality, PII, orphans."},
    "Modeller": {
        "suite": "modelling", "icon": "star", "accent": "#4F46E5",
        "blurb": "Turns the approved catalogue into a dimensional model."},
    "SourceToTargetMapper": {
        "suite": "modelling", "icon": "arrows", "accent": "#7C3AED",
        "blurb": "Writes the source-to-target mapping the build suite consumes."},
    # build
    "MappingParser": {
        "suite": "build", "icon": "doc", "accent": "#2563EB",
        "blurb": "Parses mapping documents into structured specifications."},
    "ConfigGenerator": {
        "suite": "build", "icon": "cog", "accent": "#7C3AED",
        "blurb": "Generates delta-gen YAML configuration."},
    "PipelineValidator": {
        "suite": "build", "icon": "shield", "accent": "#059669",
        "blurb": "Validates configuration and runs the schema tests."},
    "DebugEngineer": {
        "suite": "build", "icon": "bug", "accent": "#DC2626",
        "blurb": "Analyses build failures, traces root causes, proposes fixes."},
    "Executor": {
        "suite": "build", "icon": "play", "accent": "#0EA5E9",
        "blurb": "Triggers the layer orchestrator notebook in Fabric."},
    "Observer": {
        "suite": "build", "icon": "eye", "accent": "#D97706",
        "blurb": "Reads run metrics and DQ violations for a load."},
    "Reconciler": {
        "suite": "build", "icon": "balance", "accent": "#DB2777",
        "blurb": "Runs the reconciliation assertions against gold."},
    "ADOIntegrator": {
        "suite": "build", "icon": "branch", "accent": "#2563EB",
        "blurb": "Commits, tests and opens the pull request."},
    "Architect": {
        "suite": "build", "icon": "compass", "accent": "#4F46E5",
        "blurb": "Designs data models and reviews mappings."},
    "Coordinator": {
        "suite": "build", "icon": "flow", "accent": "#64748B",
        "blurb": "Orchestrates workflows and delegates to specialists."},
    "PluginDeveloper": {
        "suite": "build", "icon": "plug", "accent": "#059669",
        "blurb": "Creates delta-gen plugins for custom transformations."},
    "DeltaGenDeveloper": {
        "suite": "build", "icon": "cog", "accent": "#0891B2",
        "blurb": "Develops features in the delta-gen framework."},
}

#: Fallback rotation for an agent we've never seen (a new one shouldn't render
#: as a grey blank — it should just work, with a stable colour).
FALLBACK_ACCENTS = ["#4F46E5", "#0891B2", "#DB2777", "#D97706", "#059669", "#7C3AED"]

#: Stage → human label. Unknown stages fall back to a title-cased slug.
STAGE_LABELS = {
    "normalize": "Normalise",
    "extract": "Extract",
    "contradiction-find": "Contradiction check",
    "catalog-maintain": "Catalogue maintain",
    "decision-track": "Decision track",
    "sync-decision-index": "Decision index sync",
    "gap-analyse": "Gap analysis",
    "narrate-findings": "Narrate findings",
    "refine-types": "Refine types",
    "resolve-joins": "Resolve joins",
    "resolve-lineage": "Resolve lineage",
}


def _live_blurbs() -> dict[str, str]:
    """Read each agent's own ``description`` so the UI can't drift from code.

    Best-effort: if the package isn't importable (no venv, missing SDKs) the
    static blurbs above stand in.
    """
    out: dict[str, str] = {}
    sys.path.insert(0, str(WEB.parent / "src"))
    for mod, names in (
        ("data_platform_agents.discovery.agents",
         ["DiscoveryExtractor", "ContradictionFinder", "CatalogMaintainer",
          "DecisionTracker", "GapAnalyst"]),
        ("data_platform_agents.modelling.agents",
         ["SourceProfiler", "Modeller", "SourceToTargetMapper"]),
    ):
        try:
            m = __import__(mod, fromlist=names)
        except Exception:
            continue
        for n in names:
            cls = getattr(m, n, None)
            desc = getattr(cls, "description", None)
            name = getattr(cls, "name", None)
            if isinstance(name, str) and isinstance(desc, str):
                out[name] = " ".join(desc.split())
    return out


def agent_meta(name: str | None, blurbs: dict[str, str]) -> dict[str, str]:
    """Presentation metadata for one agent, with a graceful unknown case."""
    label = name or "Unattributed"
    meta = dict(AGENTS.get(label, {}))
    if not meta:
        idx = sum(ord(c) for c in label) % len(FALLBACK_ACCENTS)
        meta = {"suite": "other", "icon": "robot",
                "accent": FALLBACK_ACCENTS[idx], "blurb": ""}
    meta["name"] = label
    meta["key"] = "".join(c if c.isalnum() else "-" for c in label.lower())
    meta["initials"] = _initials(label)
    if label in blurbs:
        meta["blurb"] = blurbs[label]
    return meta


def _initials(name: str) -> str:
    caps = [c for c in name if c.isupper()]
    return "".join(caps[:2]) if caps else name[:2].upper()


# ---------------------------------------------------------------------------
# Turn extraction
# ---------------------------------------------------------------------------

def _text(content: Any) -> str:
    """Flatten a message content field (string, or Claude content blocks)."""
    if content is None:
        return ""
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts = []
        for block in content:
            if isinstance(block, dict):
                parts.append(block.get("text") or block.get("content") or "")
            else:
                parts.append(str(block))
        return "\n".join(p for p in parts if p)
    return str(content)


def _clip(s: str) -> dict[str, Any]:
    """Cap a text field, reporting honestly how much was withheld."""
    s = s or ""
    if len(s) <= MAX_CHARS:
        return {"text": s, "chars": len(s), "truncated": False}
    return {"text": s[:MAX_CHARS], "chars": len(s), "truncated": True}


def _pretty_json(s: str) -> str:
    """Agents mostly answer in JSON — pretty-print it so the page is readable."""
    stripped = s.strip()
    if not stripped.startswith(("{", "[")):
        return s
    try:
        return json.dumps(json.loads(stripped), indent=2, ensure_ascii=False)
    except Exception:
        return s


def to_turn(entry: dict[str, Any], blurbs: dict[str, str]) -> dict[str, Any]:
    messages = entry.get("messages") or []
    system = next((_text(m.get("content")) for m in messages
                   if m.get("role") == "system"), "")
    convo = [m for m in messages if m.get("role") != "system"]
    ask = next((_text(m.get("content")) for m in reversed(convo)
                if m.get("role") == "user"), "")

    response = entry.get("response") or {}
    say = _pretty_json(_text(response.get("content")))
    tool_calls = []
    for tc in response.get("tool_calls") or []:
        fn = (tc or {}).get("function") or {}
        args = fn.get("arguments")
        if isinstance(args, str):
            args = _pretty_json(args)
        else:
            args = json.dumps(args, indent=2, ensure_ascii=False)
        tool_calls.append({"name": fn.get("name") or "tool", "arguments": args})

    usage = response.get("usage") or {}
    agent = entry.get("agent") or _agent_from_hint(entry.get("agent_hint") or "")
    stage = entry.get("stage") or ""
    return {
        "seq": entry.get("seq"),
        "ts": entry.get("ts"),
        "agent": agent_meta(agent, blurbs),
        "stage": stage,
        "stage_label": STAGE_LABELS.get(stage, stage.replace("-", " ").title() or "—"),
        "artifact": entry.get("artifact") or "",
        "model": entry.get("model") or "",
        "provider": entry.get("provider") or "",
        "duration_ms": entry.get("duration_ms"),
        "tokens": {
            "in": usage.get("prompt_tokens", 0),
            "out": usage.get("completion_tokens", 0),
            "total": usage.get("total_tokens", 0),
        },
        "brief": _clip(system),
        "ask": _clip(ask),
        "say": _clip(say),
        "tool_calls": tool_calls,
        "tools_offered": entry.get("tools") or [],
        "context_messages": max(0, len(convo) - 1),
        "error": entry.get("error"),
    }


def _agent_from_hint(hint: str) -> str | None:
    """Last-resort attribution: match a known agent name inside the prompt's
    first line (older traces, or a call made outside any workflow scope)."""
    for name in AGENTS:
        if name.lower() in hint.lower():
            return name
    return None


# ---------------------------------------------------------------------------
# Compile
# ---------------------------------------------------------------------------

def load_entries(trace_dir: Path) -> list[dict[str, Any]]:
    entries: list[dict[str, Any]] = []
    for f in sorted(trace_dir.glob("trace-*.jsonl")):
        for line in f.read_text().splitlines():
            line = line.strip()
            if not line:
                continue
            try:
                entries.append(json.loads(line))
            except json.JSONDecodeError:
                continue  # a half-written last line while tailing a live run
    entries.sort(key=lambda e: (e.get("ts") or 0, e.get("pid") or 0, e.get("seq") or 0))
    return entries


def compile_conversation(
    trace_dir: Path,
    *,
    run_id: str,
    engagement: str = "",
    title: str = "",
) -> dict[str, Any]:
    entries = load_entries(trace_dir)
    if not entries:
        raise SystemExit(f"no trace entries found in {trace_dir}")

    blurbs = _live_blurbs()
    turns = [to_turn(e, blurbs) for e in entries]

    # stage rail — workflow order is first-appearance order, which is the
    # order the workflow actually ran them in.
    stages: list[dict[str, Any]] = []
    by_stage: dict[str, dict[str, Any]] = {}
    for t in turns:
        key = t["stage"] or "unstaged"
        s = by_stage.get(key)
        if s is None:
            s = {"key": key, "label": t["stage_label"], "turns": 0, "tokens": 0,
                 "ms": 0, "agents": [], "failed": 0}
            by_stage[key] = s
            stages.append(s)
        s["turns"] += 1
        s["tokens"] += t["tokens"]["total"]
        s["ms"] += t["duration_ms"] or 0
        s["failed"] += 1 if t["error"] else 0
        if t["agent"]["name"] not in s["agents"]:
            s["agents"].append(t["agent"]["name"])

    agents: list[dict[str, Any]] = []
    seen: set[str] = set()
    for t in turns:
        a = t["agent"]
        if a["name"] in seen:
            continue
        seen.add(a["name"])
        agents.append({**a,
                       "turns": sum(1 for x in turns if x["agent"]["name"] == a["name"]),
                       "tokens": sum(x["tokens"]["total"] for x in turns
                                     if x["agent"]["name"] == a["name"])})

    artifacts: list[str] = []
    for t in turns:
        if t["artifact"] and t["artifact"] not in artifacts:
            artifacts.append(t["artifact"])

    ts = [t["ts"] for t in turns if t["ts"]]
    started, finished = (min(ts), max(ts)) if ts else (None, None)
    return {
        "run_id": run_id,
        "title": title or f"{run_id} — agent conversation",
        "engagement": engagement,
        "meta": {
            "turns": len(turns),
            "agents": len(agents),
            "stages": len(stages),
            "artifacts": artifacts,
            "providers": sorted({t["provider"] for t in turns if t["provider"]}),
            "models": sorted({t["model"] for t in turns if t["model"]}),
            "tokens_in": sum(t["tokens"]["in"] for t in turns),
            "tokens_out": sum(t["tokens"]["out"] for t in turns),
            "tokens_total": sum(t["tokens"]["total"] for t in turns),
            "model_seconds": round(sum((t["duration_ms"] or 0) for t in turns) / 1000, 1),
            "errors": sum(1 for t in turns if t["error"]),
            "started_at": _iso(started),
            "finished_at": _iso(finished),
            "wall_seconds": round(finished - started, 1) if started and finished else None,
        },
        "stages": stages,
        "agent_roster": agents,
        "turns": turns,
    }


def _iso(ts: float | None) -> str | None:
    if not ts:
        return None
    return datetime.fromtimestamp(ts, tz=timezone.utc).isoformat(timespec="seconds")


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("trace_dir", type=Path, help="directory of trace-*.jsonl files")
    ap.add_argument("--run-id", required=True,
                    help="run id — must match web/data/runs/<id> to link up")
    ap.add_argument("--engagement", default="", help="engagement slug (e.g. kingsway)")
    ap.add_argument("--title", default="", help="page title override")
    ap.add_argument("--out", type=Path, default=None,
                    help="default: web/data/traces/<run-id>/conversation.json")
    args = ap.parse_args()

    convo = compile_conversation(args.trace_dir, run_id=args.run_id,
                                 engagement=args.engagement, title=args.title)
    out = args.out or (WEB / "data" / "traces" / args.run_id / "conversation.json")
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(convo, indent=2, ensure_ascii=False))
    m = convo["meta"]
    print(f"{out}\n  {m['turns']} turns · {m['agents']} agents · {m['stages']} stages"
          f" · {m['tokens_total']:,} tokens · {m['model_seconds']}s of model time")
    print("  now run: python web/build.py")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
