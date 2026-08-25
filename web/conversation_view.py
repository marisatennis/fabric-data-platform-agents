"""Render the agent-conversation pages from compiled traces.

Input contract: ``web/data/traces/<run-id>/conversation.json`` as produced by
``web/transcript.py``. Output: ``web/conversations/<run-id>.html`` plus an
index. Called from ``build.py`` (which owns the shared shell and passes it in,
so this module never imports back into the builder).

The page is **fully server-rendered** — every turn is in the HTML. The
JavaScript in ``shared/conversation.js`` only filters what is already there,
so the transcript stays readable with scripts off, and stays greppable.
"""

from __future__ import annotations

import html
import json
from pathlib import Path
from typing import Any, Callable

WEB = Path(__file__).resolve().parent
TRACES = WEB / "data" / "traces"
OUT_DIR = WEB / "conversations"

# ---------------------------------------------------------------------------
# Icon sprite — one 24×24 stroke glyph per agent role. Referenced by
# `<use href="#ic-<name>">`; `transcript.py` picks the name per agent.
# ---------------------------------------------------------------------------

ICONS: dict[str, str] = {
    "search": '<circle cx="11" cy="11" r="7"/><path d="M20 20l-3.6-3.6"/>',
    "scales": '<path d="M12 4v16M6 8h12M4 8l-2 6h4zM20 8l2 6h-4z"/>',
    "book": '<path d="M4 5a2 2 0 012-2h13v18H6a2 2 0 01-2-2z"/><path d="M8 3v18"/>',
    "gavel": '<path d="M3 21h9M6 15l6-6M9 4l7 7-3 3-7-7z"/><path d="M14 10l6 6"/>',
    "question": '<circle cx="12" cy="12" r="9"/><path d="M9.5 9a2.6 2.6 0 015 1c0 1.7-2.5 2-2.5 4"/>'
                '<path d="M12 17.5v.01"/>',
    "check": '<circle cx="12" cy="12" r="9"/><path d="M8 12.5l2.6 2.6L16 9.5"/>',
    "chart": '<path d="M4 20V4M4 20h16"/><path d="M8 17V11M12.5 17V7M17 17v-4"/>',
    "star": '<circle cx="12" cy="12" r="3"/><path d="M12 2v5M12 17v5M2 12h5M17 12h5"/>'
            '<path d="M5.6 5.6l3 3M15.4 15.4l3 3M18.4 5.6l-3 3M8.6 15.4l-3 3"/>',
    "arrows": '<path d="M3 8h14l-3-3M21 16H7l3 3"/>',
    "doc": '<path d="M6 3h8l5 5v13H6z"/><path d="M14 3v5h5"/><path d="M9 13h6M9 17h6"/>',
    "cog": '<circle cx="12" cy="12" r="3"/><path d="M12 2v3M12 19v3M2 12h3M19 12h3'
           'M4.9 4.9l2.2 2.2M16.9 16.9l2.2 2.2M19.1 4.9l-2.2 2.2M7.1 16.9l-2.2 2.2"/>',
    "shield": '<path d="M12 3l8 3v6c0 5-3.4 8.2-8 9-4.6-.8-8-4-8-9V6z"/><path d="M9 12l2 2 4-4"/>',
    "bug": '<rect x="8" y="8" width="8" height="12" rx="4"/><path d="M8 12H4M20 12h-4'
           'M8 17l-3 2M16 17l3 2M8 8L6 5M16 8l2-3"/>',
    "play": '<circle cx="12" cy="12" r="9"/><path d="M10 8.5l6 3.5-6 3.5z"/>',
    "eye": '<path d="M2 12s3.6-6 10-6 10 6 10 6-3.6 6-10 6-10-6-10-6z"/><circle cx="12" cy="12" r="2.6"/>',
    "balance": '<path d="M4 7h16M9 7l3-3 3 3M12 7v13M8 20h8"/>',
    "branch": '<circle cx="7" cy="5" r="2.2"/><circle cx="7" cy="19" r="2.2"/>'
              '<circle cx="17" cy="9" r="2.2"/><path d="M7 7.2v9.6M17 11.2c0 3-4 2.6-6.5 4.4"/>',
    "compass": '<circle cx="12" cy="12" r="9"/><path d="M15.5 8.5l-2 5-5 2 2-5z"/>',
    "flow": '<rect x="3" y="4" width="7" height="5" rx="1.5"/><rect x="14" y="15" width="7" height="5" rx="1.5"/>'
            '<path d="M6.5 9v6a2.5 2.5 0 002.5 2.5h5"/>',
    "plug": '<path d="M9 3v6M15 3v6M6 9h12v3a6 6 0 01-12 0z"/><path d="M12 18v3"/>',
    "robot": '<rect x="4" y="8" width="16" height="11" rx="3"/><path d="M12 4v4"/>'
             '<circle cx="9" cy="13" r="1.2"/><circle cx="15" cy="13" r="1.2"/>',
    "file": '<path d="M6 3h8l5 5v13H6z"/><path d="M14 3v5h5"/>',
}


#: Travels with the sprite so an icon renders correctly on ANY page that
#: embeds it — the index card avatars don't load conversation.css.
_SPRITE_STYLE = (
    ".ic{width:1em;height:1em;flex:none;display:block;fill:none;stroke:currentColor;"
    "stroke-width:1.7;stroke-linecap:round;stroke-linejoin:round}"
    # inside a round/rounded avatar the glyph scales to the badge, not the text
    ".av .ic{width:60%;height:60%}")


def _sprite() -> str:
    syms = "".join(
        f'<symbol id="ic-{k}" viewBox="0 0 24 24">{v}</symbol>' for k, v in ICONS.items())
    return (f'<style>{_SPRITE_STYLE}</style>'
            f'<svg style="display:none" aria-hidden="true">{syms}</svg>')


def _icon(name: str, cls: str = "") -> str:
    ref = name if name in ICONS else "robot"
    classes = f"ic {cls}".strip()
    return (f'<svg class="{classes}" viewBox="0 0 24 24" aria-hidden="true">'
            f'<use href="#ic-{ref}"/></svg>')


# ---------------------------------------------------------------------------
# Rendering
# ---------------------------------------------------------------------------

def _fmt_tokens(n: int) -> str:
    if n >= 1_000_000:
        return f"{n / 1_000_000:.1f}M"
    if n >= 1_000:
        return f"{n / 1_000:.1f}k"
    return str(n)


def _fmt_ms(ms: int | None) -> str:
    if not ms:
        return "—"
    return f"{ms / 1000:.1f}s" if ms >= 1000 else f"{ms}ms"


def _block(payload: dict[str, Any], esc: Callable[[Any], str]) -> str:
    """A clipped text field, with an honest marker when it was truncated."""
    body = f"<pre>{esc(payload.get('text', ''))}</pre>"
    if payload.get("truncated"):
        withheld = payload["chars"] - len(payload["text"])
        body += (f'<span class="cv-trunc">⋯ {withheld:,} more characters not shown '
                 f'(full payload is in the trace file)</span>')
    return body


#: Replies longer than this are clamped with a "show full reply" toggle. An
#: extraction answer runs to hundreds of lines; unclamped, one turn buries the
#: other thirty and the conversation stops reading as a conversation.
CLAMP_CHARS = 1_400


def _say(turn: dict[str, Any], esc: Callable[[Any], str]) -> str:
    """The agent's actual reply — the thing a reader came for."""
    payload = turn["say"]
    text = payload.get("text", "")
    if not text.strip():
        if turn["tool_calls"]:
            return '<div class="cv-say"><div class="empty">— answered with tool calls only</div></div>'
        return '<div class="cv-say"><div class="empty">— no content returned</div></div>'
    stripped = text.lstrip()
    if stripped.startswith(("{", "[")):
        inner = f"<pre>{esc(text)}</pre>"
    else:
        inner = "".join(f"<p>{esc(p)}</p>" for p in text.split("\n\n") if p.strip())
    if payload.get("truncated"):
        withheld = payload["chars"] - len(text)
        inner += f'<span class="cv-trunc">⋯ {withheld:,} more characters not shown</span>'

    if len(text) <= CLAMP_CHARS:
        return f'<div class="cv-say">{inner}</div>'
    # Checkbox + sibling selector: expands with no JavaScript, and the full
    # text is in the DOM either way so browser find-in-page still hits it.
    eid = f"exp-{turn['seq']}"
    return (f'<input type="checkbox" class="cv-exp" id="{eid}">'
            f'<div class="cv-say clamped">{inner}</div>'
            f'<label class="cv-expand" for="{eid}"></label>')


def _turn_html(turn: dict[str, Any], esc: Callable[[Any], str]) -> str:
    a = turn["agent"]
    meta = []
    if turn["model"]:
        meta.append(esc(turn["model"]))
    meta.append(_fmt_ms(turn["duration_ms"]))
    if turn["tokens"]["total"]:
        meta.append(f'{_fmt_tokens(turn["tokens"]["in"])} in / '
                    f'{_fmt_tokens(turn["tokens"]["out"])} out')

    tools = "".join(
        f'<div class="cv-tool"><div class="t">{_icon("cog")}{esc(t["name"])}</div>'
        f'<pre>{esc(t["arguments"])}</pre></div>' for t in turn["tool_calls"])
    err = f'<div class="cv-err">{esc(turn["error"])}</div>' if turn["error"] else ""

    more = []
    if turn["ask"]["text"].strip():
        more.append(f'<details><summary>What it was asked '
                    f'({turn["ask"]["chars"]:,} chars'
                    + (f', + {turn["context_messages"]} earlier messages'
                       if turn["context_messages"] else "")
                    + f')</summary>{_block(turn["ask"], esc)}</details>')
    if turn["brief"]["text"].strip():
        more.append(f'<details class="cv-brief"><summary>Its briefing — system prompt '
                    f'({turn["brief"]["chars"]:,} chars)</summary>'
                    f'{_block(turn["brief"], esc)}</details>')
    if turn["tools_offered"]:
        more.append('<details><summary>Tools offered ('
                    + str(len(turn["tools_offered"])) + ')</summary><pre>'
                    + esc("\n".join(str(t) for t in turn["tools_offered"]))
                    + "</pre></details>")

    searchable = " ".join([
        a["name"], turn["stage_label"], turn["artifact"],
        turn["say"]["text"][:4000], turn["ask"]["text"][:2000],
    ]).lower()

    role = (f'<div class="cv-role">{esc(a["blurb"])}</div>' if a.get("blurb") else "")
    return f"""
<article class="cv-turn{' errored' if turn['error'] else ''}" id="turn-{turn['seq']}"
  style="--a:{a['accent']}" data-agent="{a['key']}" data-stage="{esc(turn['stage'])}"
  data-search="{html.escape(searchable, quote=True)}">
  <div class="av" title="{esc(a['name'])}">{_icon(a['icon'])}</div>
  <div class="cv-card">
    <div class="cv-head">
      <span class="who">{esc(a['name'])}</span>
      <span class="stg">{esc(turn['stage_label'])}</span>
      <span class="meta">{"".join(f"<span>{m}</span>" for m in meta)}</span>
    </div>{role}
    {_say(turn, esc)}{tools}{err}
    <div class="cv-more">{"".join(more)}</div>
  </div>
</article>"""


def _rail(convo: dict[str, Any], esc: Callable[[Any], str]) -> str:
    items = []
    for s in convo["stages"]:
        first = next((t["seq"] for t in convo["turns"] if (t["stage"] or "unstaged") == s["key"]), None)
        cls = " class='failed'" if s["failed"] else ""
        items.append(
            f'<li><a href="#turn-{first}"{cls}><span class="lbl">{esc(s["label"])}'
            f'<span class="sub">{s["turns"]} turn{"s" if s["turns"] != 1 else ""} · '
            f'{_fmt_tokens(s["tokens"])} tok</span></span></a></li>')
    return (f'<aside class="cv-rail"><h4>Workflow</h4><ol>{"".join(items)}</ol></aside>')


def _controls(convo: dict[str, Any], esc: Callable[[Any], str]) -> str:
    chips = "".join(
        f'<button class="cv-filter" data-agent="{a["key"]}" style="--a:{a["accent"]}" '
        f'title="{esc(a.get("blurb", ""))}">'
        f'<span class="av" style="background:color-mix(in srgb,{a["accent"]} 15%,transparent);'
        f'color:{a["accent"]};display:grid;place-items:center">'
        f'{_icon(a["icon"], "flt")}</span>{esc(a["name"])} <span class="n">{a["turns"]}</span></button>'
        for a in convo["agent_roster"])
    return f"""<div class="cv-controls">
  {chips}
  <span class="grow"><input class="cv-search" type="search" placeholder="Search what the agents said…"></span>
  <label class="cv-toggle"><input type="checkbox" id="cv-show-brief"> system prompts</label>
</div>"""


def available() -> set[str]:
    """Run ids with a compiled conversation — so other pages can link to them."""
    if not TRACES.exists():
        return set()
    return {d.name for d in TRACES.iterdir() if (d / "conversation.json").exists()}


def build_conversation_pages(
    site: dict,
    *,
    shell: Callable[..., str],
    esc: Callable[[Any], str],
) -> list[dict[str, Any]]:
    """Render every compiled conversation. Returns index metadata for callers."""
    built: list[dict[str, Any]] = []
    OUT_DIR.mkdir(exist_ok=True)
    if not TRACES.exists():
        _write_empty_index(shell)
        return built

    for d in sorted(TRACES.iterdir()):
        src = d / "conversation.json"
        if not src.exists():
            continue
        convo = json.loads(src.read_text())
        m = convo["meta"]
        run_id = convo["run_id"]

        # Group the timeline by artifact — a discovery run walks the
        # engagement's artifacts in date order, and that is the story.
        body_parts, current = [], object()
        for t in convo["turns"]:
            if t["artifact"] != current:
                current = t["artifact"]
                if current:
                    body_parts.append(
                        f'<div class="cv-artifact">{_icon("file")}<span>discussing</span>'
                        f'<code>{esc(current)}</code></div>')
            body_parts.append(_turn_html(t, esc))

        kpis = "".join([
            f'<div class="scard kpi"><div class="v">{m["turns"]}</div>'
            f'<div class="l">turns</div><div class="s">LLM exchanges</div></div>',
            f'<div class="scard kpi"><div class="v">{m["agents"]}</div>'
            f'<div class="l">agents</div><div class="s">across {m["stages"]} stages</div></div>',
            f'<div class="scard kpi"><div class="v">{_fmt_tokens(m["tokens_total"])}</div>'
            f'<div class="l">tokens</div><div class="s">{_fmt_tokens(m["tokens_in"])} in / '
            f'{_fmt_tokens(m["tokens_out"])} out</div></div>',
            f'<div class="scard kpi"><div class="v">{m["model_seconds"]:.0f}s</div>'
            f'<div class="l">model time</div><div class="s">'
            + (f'{m["wall_seconds"]:.0f}s wall clock' if m["wall_seconds"] else "&nbsp;")
            + "</div></div>",
        ])

        run_link = (f'<p class="cv-count" style="margin-top:18px">'
                    f'<a href="../runs/{esc(run_id)}.html">← scorecard for this run</a></p>'
                    if (WEB / "runs" / f"{run_id}.html").exists() else "")

        badge = (f'<span class="badge">{m["errors"]} failed call'
                 f'{"s" if m["errors"] != 1 else ""}</span>' if m["errors"] else "")
        hero = (f'<h1>Agent conversation{badge}</h1>'
                f'<div class="sub">Every exchange between the agents in '
                f'<b>{esc(run_id)}</b> — who spoke, what they were asked, and what they '
                f'said back. '
                + (f'{len(m["artifacts"])} artifact'
                   f'{"s" if len(m["artifacts"]) != 1 else ""} · ' if m["artifacts"] else "")
                + f'{esc(", ".join(m["models"]) or "—")} on '
                  f'{esc(", ".join(m["providers"]) or "—")}.</div>')
        crumbs = ('<div class="crumbs" style="color:rgba(255,255,255,.75)">'
                  f'<a style="color:inherit" href="index.html">conversations</a> / '
                  f'{esc(run_id)}</div>')

        body = f"""{_sprite()}
  <div class="site-cards">{kpis}</div>
  {_controls(convo, esc)}
  <div class="cv-wrap" data-conversation>
    {_rail(convo, esc)}
    <div>
      <p class="cv-count">{m['turns']} turns</p>
      {''.join(body_parts)}
      <div class="cv-none" style="display:none">Nothing matches that filter.</div>
      {run_link}
    </div>
  </div>
  <link rel="stylesheet" href="../shared/conversation.css">
  <script src="../shared/conversation.js"></script>"""

        (OUT_DIR / f"{run_id}.html").write_text(
            shell(title=f"Conversation · {run_id}", prefix="../",
                  active="conversations", hero=hero, body=body, crumbs=crumbs))
        built.append({"run_id": run_id, "engagement": convo.get("engagement", ""),
                      "meta": m, "agents": convo["agent_roster"]})

    if not built:
        _write_empty_index(shell)
    else:
        cards = "".join(
            f'<a class="scard" href="{esc(b["run_id"])}.html">'
            f'<h3>{esc(b["run_id"])}</h3>'
            f'<div class="muted" style="margin:6px 0 10px">'
            f'{b["meta"]["turns"]} turns · {b["meta"]["agents"]} agents · '
            f'{_fmt_tokens(b["meta"]["tokens_total"])} tokens</div>'
            + "".join(
                f'<span class="av" title="{esc(a["name"])}" style="display:inline-grid;'
                f'place-items:center;width:26px;height:26px;border-radius:8px;margin-right:4px;'
                f'background:color-mix(in srgb,{a["accent"]} 14%,transparent);color:{a["accent"]}">'
                f'{_icon(a["icon"])}</span>' for a in b["agents"])
            + "</a>"
            for b in built)
        hero = ("<h1>Conversations</h1><div class='sub'>The agents' own transcript — "
                "every prompt and reply from a run, in workflow order. Captured by the "
                "trace layer (<code>CLAUDE_TRACE_DIR</code>), compiled by "
                "<code>web/transcript.py</code>.</div>")
        (OUT_DIR / "index.html").write_text(
            shell(title="Conversations", prefix="../", active="conversations",
                  hero=hero,
                  body=f'{_sprite()}<div class="site-cards wide" style="margin-top:-30px">'
                       f'{cards}</div>'))
    return built


HERO_SUB = ("The agents' own transcript — every prompt and reply from a run, in "
            "workflow order. Captured by the trace layer "
            "(<code>CLAUDE_TRACE_DIR</code>), compiled by "
            "<code>web/transcript.py</code>.")


def _write_empty_index(shell: Callable[..., str]) -> None:
    """No traces yet: say so, and say exactly how to capture one. An empty
    state that teaches the workflow beats a 404 from the topbar link."""
    body = """<div class="panel" style="margin-top:-30px;padding:26px">
  <h3 style="margin:0 0 8px">No conversations captured yet</h3>
  <p class="muted" style="font-size:14px;line-height:1.6">
    Tracing is off by default — a run only records its conversation when
    <code>CLAUDE_TRACE_DIR</code> is set. To capture one:</p>
  <pre style="background:#f8fafc;border:1px solid var(--line);border-radius:10px;
    padding:14px;overflow-x:auto;font-size:12.5px;line-height:1.6"><code>export CLAUDE_TRACE_DIR=/tmp/dp-trace
python scripts/run_kingsway_discovery_e2e.py --out runs/my-run
python web/transcript.py $CLAUDE_TRACE_DIR --run-id my-run --engagement kingsway
python web/build.py</code></pre>
</div>"""
    (OUT_DIR / "index.html").write_text(
        shell(title="Conversations", prefix="../", active="conversations",
              hero=f"<h1>Conversations</h1><div class='sub'>{HERO_SUB}</div>",
              body=body))
