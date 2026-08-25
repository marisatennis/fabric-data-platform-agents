#!/usr/bin/env python3
"""Reusable renderer: requirements-catalog.yaml -> a standalone, navigable catalogue explorer.

The Discovery Agent emits a `requirements-catalog.yaml` per engagement. This turns
any such file into a Delivery Partner-themed static site (KPI dashboard + left navigator + search +
conceptual & logical models + every catalogue section), cross-referenced and citation-backed.

Usage (run with the repo venv so PyYAML is available):
    .venv/bin/python web/catalog-explorer/render.py \
        [catalogs/<engagement>-requirements-catalog.yaml] \
        [--questionnaire catalogs/<engagement>-questionnaire.md] \
        [--out index.html]

Defaults render the Meridian worked example to web/catalog-explorer/index.html.

Look & behaviour live in assets/explorer.css + assets/explorer.js (engagement-agnostic —
the dashboard, counts and search all compute client-side from the rendered DOM).
Palette/logo live in ../brand/ (shared with the agent showcase). Nothing here is hardcoded
to Meridian: every section is generated from the yaml.
"""
from __future__ import annotations
import argparse, html, os, sys
sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..', 'shared'))
from icons import icon  # inline SVG icons — no emojis on the site
from math import cos, sin, radians

HERE = os.path.dirname(os.path.abspath(__file__))

# ---------- status / severity colours (match the catalogue house style) ----------
STATUS = {
    'approved':  ('#0a7d4d', '#e6f6ee'),
    'confirmed': ('#00338d', '#e7f0ff'),
    'draft':     ('#64748b', '#eef2f7'),
    'proposed':  ('#b45309', '#fdeccd'),
    'open':      ('#b45309', '#fdeccd'),
    'in-review': ('#b45309', '#fdeccd'),
    'rejected':  ('#b91c1c', '#fde7e7'),
}
SEV = {
    'high':   ('#b91c1c', '#fde7e7'),
    'medium': ('#b45309', '#fdeccd'),
    'low':    ('#64748b', '#eef2f7'),
}


def esc(s) -> str:
    return html.escape('' if s is None else str(s), quote=False)


def att(s) -> str:
    return html.escape('' if s is None else str(s), quote=True)


def pill(text, kind=None) -> str:
    c, b = (STATUS.get((text or '').lower()) or SEV.get((text or '').lower()) or ('#64748b', '#eef2f7'))
    if kind == 'sev':
        c, b = SEV.get((text or '').lower(), ('#64748b', '#eef2f7'))
    return f'<span class="pill" style="color:{c};background:{b}">{esc(text)}</span>'


def chip(p) -> str:
    """Owner/sponsor chip. p = {name, role, email} (any may be missing)."""
    if not p:
        return '<span class="muted">—</span>'
    name = (p.get('name') or '').strip()
    role = (p.get('role') or 'stakeholder').strip()
    email = (p.get('email') or '').strip()
    if not name or name.upper() == 'TBD':
        return f'<span class="chip tbd" title="{att(role)}">TBD<span class="crole">{esc(role)}</span></span>'
    title = f'{role} · {email}' if email else role
    return f'<span class="chip" title="{att(title)}">{esc(name)}<span class="crole">{esc(role)}</span></span>'


def reflink(ref) -> str:
    return f'<a class="reflink" onclick="return goRef(\'item-{att(ref)}\')">{esc(ref)}</a>'


def reflinks(ids) -> str:
    ids = [i for i in (ids or []) if i]
    return ' '.join(reflink(i) for i in ids) if ids else '<span class="muted">—</span>'


def cites(sources) -> str:
    if not sources:
        return ''
    out = []
    for s in sources:
        t = (s.get('type') or '').lower()
        if t == 'questionnaire':
            ref = s.get('ref', '')
            out.append(f'<span class="cite" title="questionnaire {att(ref)}">{icon('file-text', 12)} {esc(ref)}</span>')
        elif t == 'transcript':
            ts = s.get('timestamp', '')
            q = s.get('quote', '')
            out.append(f'<span class="cite" title="{att(q)}">{icon('mic', 12)} {esc(ts)}</span>')
        elif t == 'email':
            mid = s.get('msg_id', s.get('ref', 'email'))
            out.append(f'<span class="cite" title="email {att(mid)}">{icon('mail', 12)} {esc(s.get("ref","email"))}</span>')
    return '<div class="cites">' + ''.join(out) + '</div>' if out else ''


# ---------------------------------------------------------------- SVG: conceptual star
def conceptual_svg(fact, dims_by_id) -> str:
    dim_ids = fact.get('conformed_dimensions', []) or []
    rx, ry = 178, 110
    W, H = 2 * rx + 204, 2 * ry + 96
    cx0, cy0 = W / 2, H / 2
    fw, fh = 156, 52
    dw, dh = 132, 38
    lines, nodes = [], []
    pts = []
    n = max(1, len(dim_ids))
    for i, did in enumerate(dim_ids):
        ang = radians(-90 + i * (360.0 / n))
        cx, cy = cx0 + rx * cos(ang), cy0 + ry * sin(ang)
        pts.append((did, cx, cy))
        lines.append(f'<line x1="{cx0:.1f}" y1="{cy0:.1f}" x2="{cx:.1f}" y2="{cy:.1f}" class="cl"/>')
    fact_name = fact.get('name', 'fact')
    nodes.append(
        f'<g class="cnode fact"><rect x="{cx0-fw/2:.1f}" y="{cy0-fh/2:.1f}" width="{fw}" height="{fh}" rx="10"/>'
        f'<text x="{cx0:.1f}" y="{cy0-4:.1f}" class="ct ctf">{esc(fact_name)}</text>'
        f'<text x="{cx0:.1f}" y="{cy0+13:.1f}" class="cts">fact · {esc(fact.get("grain",""))}</text></g>')
    for did, cx, cy in pts:
        d = dims_by_id.get(did, {})
        did_label = d.get('id', '')
        nodes.append(
            f'<g class="cnode dim" onclick="goRef(\'item-{att(did_label)}\')">'
            f'<rect x="{cx-dw/2:.1f}" y="{cy-dh/2:.1f}" width="{dw}" height="{dh}" rx="9"/>'
            f'<text x="{cx:.1f}" y="{cy-2:.1f}" class="ct">{esc(d.get("name",did))}</text>'
            f'<text x="{cx:.1f}" y="{cy+12:.1f}" class="cts">{esc(did_label)}</text></g>')
    cap = ''
    se = (fact.get('source_silver_entities') or [None])[0]
    if se:
        cap = (f'<div class="muted small" style="text-align:center">{icon('star', 12)} schema for <b>{esc(fact_name)}</b> '
               f'— sourced from {reflink(se)}</div>')
    return (f'<div class="card detail" style="padding:14px"><svg viewBox="0 0 {W:.0f} {H:.0f}" class="concept" '
            f'xmlns="http://www.w3.org/2000/svg">' + ''.join(lines) + ''.join(nodes) + '</svg>' + cap + '</div>')


# ---------------------------------------------------------------- SVG: logical ERD
def _col_short(c):
    key = (c.get('key') or '').lower()
    nm = c.get('name', '')
    if key == 'surrogate':
        return nm + ' · PK', 'k'
    if key == 'natural':
        return nm + ' · NK', 'k'
    if key == 'foreign':
        ref = (c.get('references') or '').split('.')[0]
        return f'{nm} → {ref}', ('bad' if c.get('dq_flag') else 'k')
    return nm, ''


def logical_erd_svg(lm) -> str:
    ents = {e['id']: e for e in lm.get('entities', [])}
    dims = [e for e in lm.get('entities', []) if e.get('kind') == 'dimension']
    facts = [e for e in lm.get('entities', []) if e.get('kind') == 'fact']
    rels = lm.get('relationships', [])
    if not facts:
        return ''
    fact = facts[0]
    BW, pad, gap = 190, 14, 24
    n = max(1, len(dims))
    W = max(660, n * (BW + gap) + gap)
    # dimension boxes across the top
    def box_lines(e, maxn=4):
        cols = e.get('columns', [])
        shown = cols[:maxn]
        rows = [_col_short(c) for c in shown]
        more = len(cols) - len(shown)
        return rows, more
    dim_h = 112
    fact_h = 30 + len(fact.get('columns', [])) * 18 + 12
    top_y = 18
    fact_y = top_y + dim_h + 82
    svgW, svgH = W, fact_y + fact_h + 18
    centers = {}
    parts = []
    # place dims
    span = n * BW + (n - 1) * gap
    x0 = (W - span) / 2
    for i, e in enumerate(dims):
        x = x0 + i * (BW + gap)
        centers[e['id']] = (x + BW / 2, top_y + dim_h)
        rows, more = box_lines(e)
        parts.append(f'<g class="ent" onclick="goRef(\'lm-{att(e["id"])}\')">'
                     f'<rect class="box" x="{x:.0f}" y="{top_y}" width="{BW}" height="{dim_h}" rx="9"/>'
                     f'<text class="eh" x="{x+10:.0f}" y="{top_y+19}">{esc(e["id"])}</text>'
                     f'<line x1="{x:.0f}" y1="{top_y+28}" x2="{x+BW:.0f}" y2="{top_y+28}" stroke="#dbe3f0"/>')
        yy = top_y + 46
        for label, cls in rows:
            parts.append(f'<text class="er {cls}" x="{x+10:.0f}" y="{yy}">{esc(label)}</text>')
            yy += 18
        if more > 0:
            parts.append(f'<text class="er" x="{x+10:.0f}" y="{yy}" fill="#64748b">… +{more} more</text>')
        parts.append('</g>')
    # fact box (centre-bottom)
    FW = min(320, W - 40)
    fx = (W - FW) / 2
    cf = (fx + FW / 2, fact_y)
    parts_fact = [f'<g class="ent fact" onclick="goRef(\'lm-{att(fact["id"])}\')">'
                  f'<rect class="box" x="{fx:.0f}" y="{fact_y}" width="{FW:.0f}" height="{fact_h}" rx="9"/>'
                  f'<text class="eh" x="{fx+10:.0f}" y="{fact_y+19}">{esc(fact["id"])}</text>'
                  f'<line x1="{fx:.0f}" y1="{fact_y+28}" x2="{fx+FW:.0f}" y2="{fact_y+28}" stroke="#9bb4d6"/>']
    yy = fact_y + 46
    for c in fact.get('columns', []):
        key = (c.get('key') or '').lower()
        nm = c.get('name', '')
        if key == 'foreign':
            ref = (c.get('references') or '').split('.')[0]
            txt = f'{nm} → {ref}'
            fill = '#b91c1c' if c.get('dq_flag') else '#00338d'
            extra = ' ' + icon('alert', 11) if c.get('dq_flag') else ''
            parts_fact.append(f'<text class="er k" x="{fx+10:.0f}" y="{yy}" fill="{fill}">{esc(txt)}{extra}</text>')
        elif c.get('measure'):
            parts_fact.append(f'<text class="er" x="{fx+10:.0f}" y="{yy}" fill="#64748b">{esc(nm)} · measure</text>')
        elif key in ('surrogate', 'natural'):
            parts_fact.append(f'<text class="er k" x="{fx+10:.0f}" y="{yy}">{esc(nm)} · {"PK" if key=="surrogate" else "NK"}</text>')
        else:
            parts_fact.append(f'<text class="er" x="{fx+10:.0f}" y="{yy}">{esc(nm)}</text>')
        yy += 18
    parts_fact.append('</g>')
    # relationship lines fact -> dim
    rel_lines = []
    for r in rels:
        to = r.get('to')
        if to not in centers:
            continue
        dx, dy = centers[to]
        broken = r.get('status') == 'broken' or r.get('dq_flag')
        cls = 'erel broken' if broken else 'erel'
        rel_lines.append(f'<line class="{cls}" x1="{cf[0]:.0f}" y1="{fact_y}" x2="{dx:.0f}" y2="{dy:.0f}"/>')
        lab = r.get('from_column', '')
        if r.get('dq_flag'):
            lab += f' {icon("alert", 11)} {r["dq_flag"]}'
        mx, my = (cf[0] + dx) / 2, (fact_y + dy) / 2 - 4
        lcls = 'elab broken' if broken else 'elab'
        click = f' onclick="return goRef(\'item-{att(r["dq_flag"])}\')"' if r.get('dq_flag') else ''
        rel_lines.append(f'<text class="{lcls}" x="{mx:.0f}" y="{my:.0f}"{click}>{esc(lab)}</text>')
    svg = (f'<svg viewBox="0 0 {svgW:.0f} {svgH:.0f}" class="erd" xmlns="http://www.w3.org/2000/svg">'
           + ''.join(rel_lines) + ''.join(parts) + ''.join(parts_fact) + '</svg>')
    legend = ('<div class="legend" style="margin:6px 0 12px"><span class="kbadge pk">PK</span> surrogate &nbsp; '
              '<span class="kbadge nk">NK</span> natural &nbsp; <span class="kbadge fk">FK</span> foreign key &nbsp; '
              '<span class="kbadge scd">SCD2</span> history &nbsp; <span class="kbadge bad">'
              + icon('alert', 11) + '</span> DQ flag</div>')
    return f'<div class="card detail" style="padding:14px">{svg}</div>{legend}'


def logical_entity_cards(lm) -> str:
    out = []
    for e in lm.get('entities', []):
        kind = e.get('kind', 'entity')
        meta = []
        if e.get('grain'):
            meta.append(f'grain {esc(e["grain"])}')
        if e.get('scd'):
            meta.append(f'SCD {esc(e["scd"])}' if e['scd'] != 'none' else '')
        if e.get('source_silver_entity'):
            meta.append('from ' + reflink(e['source_silver_entity']))
        meta = ' · '.join(m for m in meta if m)
        rows = []
        for c in e.get('columns', []):
            key = (c.get('key') or '').lower()
            kb = {'surrogate': '<span class="kbadge pk">PK</span>', 'natural': '<span class="kbadge nk">NK</span>',
                  'foreign': '<span class="kbadge fk">FK</span>', 'scd2': '<span class="kbadge scd">SCD2</span>',
                  'grain': '<span class="kbadge scd">grain</span>', 'watermark': '<span class="kbadge scd">watermark</span>'}.get(key, '')
            if c.get('measure'):
                kb = kb or '<span class="kbadge scd">measure</span>'
            note = c.get('description') or c.get('note') or ''
            if c.get('references'):
                kb = f'<span class="kbadge fk">FK → {esc(c["references"].split(".")[0])}</span>'
            if c.get('dq_flag'):
                kb += f' <span class="kbadge bad">{icon("alert", 11)} {reflink(c["dq_flag"])}</span>'
                note = note or c.get('note', '')
            pii = '<span class="pill" style="color:#b91c1c;background:#fde7e7">PII</span>' if c.get('pii') else ''
            rows.append(f'<tr><td class="mono">{esc(c.get("name",""))}</td><td class="mono">{esc(c.get("data_type",""))}</td>'
                        f'<td class="muted">{"yes" if c.get("nullable") else "no"}</td><td>{kb}</td>'
                        f'<td>{esc(note)} {pii}</td></tr>')
        out.append(f'<div class="lment" id="lm-{att(e["id"])}"><div class="srchead"><span class="id">{esc(e["id"])}</span> '
                   f'<b>{esc(kind)}</b> <span class="muted">{meta}</span></div>'
                   '<table class="cat"><thead><tr><th>Column</th><th>Type</th><th>Null?</th><th>Key</th><th>Notes</th></tr></thead>'
                   f'<tbody>{"".join(rows)}</tbody></table></div>')
    return ''.join(out)


# ---------------------------------------------------------------- catalogue sections
def sec_conceptual(cat):
    facts = cat.get('facts', [])
    dims_by_id = {d['name']: d for d in cat.get('dimensions', [])}
    # conceptual nodes reference dimension *ids*; map by name used in conformed_dimensions
    dmap = {}
    for d in cat.get('dimensions', []):
        dmap[d['name']] = d
    if not facts or not cat.get('dimensions'):
        return '', False
    body = ''.join(conceptual_svg(f, dmap) for f in facts)
    h = ('<h3 id="cat-conceptual">Conceptual model <span class="muted small">— which dimensions relate to '
         'which fact (click a node)</span></h3>')
    return h + body, True


def sec_logical(cat):
    lm = cat.get('logical_model')
    if not lm or not lm.get('entities'):
        return '', False
    note = lm.get('note', '')
    h = (f'<h3 id="cat-logical">Logical model <span class="muted small">— entities, columns, keys &amp; '
         f'relationships{(" · "+esc(lm.get("generated_by"))) if lm.get("generated_by") else ""}</span></h3>')
    return h + logical_erd_svg(lm) + logical_entity_cards(lm), True


def sec_use_cases(cat):
    ucs = cat.get('use_cases', [])
    if not ucs:
        return '', False
    rows = []
    for u in ucs:
        links = reflinks(u.get('linked_decisions'))
        rows.append(f'<tr id="item-{att(u["id"])}"><td class="id">{esc(u["id"])}</td>'
                    f'<td><b>{esc(u.get("title",""))}</b><div class="muted">{esc(u.get("audience",""))}</div></td>'
                    f'<td>{chip(u.get("sponsor"))}</td><td>{esc(u.get("success_criteria",""))}</td>'
                    f'<td>{pill(u.get("status"))}</td><td>{links}{cites(u.get("source"))}</td></tr>')
    h = '<h3 id="cat-uc">Use cases</h3>'
    return h + ('<table class="cat"><thead><tr><th>ID</th><th>Use case</th><th>Sponsor</th>'
                '<th>Success criteria</th><th>Status</th><th>Links</th></tr></thead><tbody>'
                + ''.join(rows) + '</tbody></table>'), True


def sec_user_stories(cat):
    us = cat.get('user_stories', [])
    if not us:
        return '', False
    rows = []
    for s in us:
        retired = bool(s.get('superseded_by'))
        sup = (f'<div class="sup">→ superseded by {reflink(s["superseded_by"])}</div>' if retired else '')
        rows.append(f'<tr id="item-{att(s["id"])}"{" class=\"retired\"" if retired else ""}>'
                    f'<td class="id">{esc(s["id"])}</td><td>{esc(s.get("story",""))}{sup}</td>'
                    f'<td>{reflink(s.get("use_case")) if s.get("use_case") else "<span class=\"muted\">—</span>"}</td>'
                    f'<td>{chip(s.get("owner"))}</td><td>{reflinks(s.get("linked_sources"))}</td>'
                    f'<td>{reflinks(s.get("linked_metrics"))}</td><td>{pill(s.get("status"))}</td>'
                    f'<td>{cites(s.get("source"))}</td></tr>')
    h = ('<h3 id="cat-us">User stories <label class="tg"><input type="checkbox" id="hideRetired"> '
         'hide retired</label></h3>')
    return h + ('<table class="cat" id="storyTable"><thead><tr><th>ID</th><th>Story</th><th>Use case</th>'
                '<th>Owner</th><th>Sources</th><th>Metrics</th><th>Status</th><th>Src</th></tr></thead><tbody>'
                + ''.join(rows) + '</tbody></table>'), True


def sec_sources(cat):
    srcs = cat.get('sources', [])
    if not srcs:
        return '', False
    cards = []
    for s in srcs:
        vol = s.get('volume') or {}
        if vol:
            rows = vol.get('largest_table_rows')
            gb = vol.get('total_gb')
            gr = vol.get('annual_growth_pct')
            volstr = ', '.join(x for x in [
                f'{rows:,} rows' if rows else '',
                f'{gb} GB' if gb else '',
                f'+{gr}%/yr' if gr else ''] if x) or '—'
        else:
            volstr = '—'
        if s.get('contains_pii'):
            pii = ('<span class="pill" style="color:#b91c1c;background:#fde7e7">PII: '
                   + esc(', '.join(s.get('pii_categories', []))) + '</span>')
        else:
            pii = '<span class="muted">no PII</span>'
        owners = (f'<div><span class="lab">Business</span>{chip(s.get("business_owner"))}</div>'
                  f'<div><span class="lab">Technical</span>{chip(s.get("technical_owner"))}</div>'
                  f'<div><span class="lab">Data</span>{chip(s.get("data_owner"))}</div>')
        meta = (f'<span>Access: <b>{esc(s.get("access_method","—"))}</b></span>'
                f'<span>Refresh: <b>{esc(s.get("refresh_cadence","—"))}</b></span>'
                f'<span>Volume: <b>{esc(volstr)}</b></span>'
                f'<span>Class: <b>{esc(s.get("data_classification","—"))}</b></span>{pii}')
        cards.append(f'<div class="srccard" id="item-{att(s["id"])}"><div class="srchead">'
                     f'<span class="id">{esc(s["id"])}</span> <b>{esc(s.get("name",""))}</b> '
                     f'<span class="muted">{esc(s.get("vendor",""))}</span> {pill(s.get("status"))}</div>'
                     f'<div class="owners">{owners}</div><div class="srcmeta">{meta}</div>{cites(s.get("source"))}</div>')
    return '<h3 id="cat-src">Source systems</h3>' + ''.join(cards), True


def sec_dq(cat):
    dq = cat.get('data_quality_findings', [])
    if not dq:
        return '', False
    rows = []
    for d in dq:
        rows.append(f'<tr id="item-{att(d["id"])}"><td class="id">{esc(d["id"])}</td>'
                    f'<td>{reflink(d.get("source_id")) if d.get("source_id") else "—"}</td>'
                    f'<td>{esc(d.get("issue",""))}</td><td>{pill(d.get("severity"),"sev")}</td>'
                    f'<td>{reflinks(d.get("affects_user_stories"))}</td><td>{chip(d.get("owner"))}</td>'
                    f'<td>{esc(d.get("remediation",""))}</td><td>{pill(d.get("status"))}</td></tr>')
    return '<h3 id="cat-dq">Data-quality findings</h3>' + (
        '<table class="cat"><thead><tr><th>ID</th><th>Source</th><th>Issue</th><th>Sev</th>'
        '<th>Affects</th><th>Owner</th><th>Remediation</th><th>Status</th></tr></thead><tbody>'
        + ''.join(rows) + '</tbody></table>'), True


def sec_silver(cat):
    se = cat.get('silver_entities', [])
    if not se:
        return '', False
    rows = []
    for e in se:
        bk = ' '.join(f'<span class="kv">{esc(k)}</span>' for k in e.get('business_key', []))
        rows.append(f'<tr id="item-{att(e["id"])}"><td class="id">{esc(e["id"])}</td>'
                    f'<td><b>{esc(e.get("name",""))}</b></td><td>{esc(e.get("grain",""))}</td>'
                    f'<td>{bk}</td><td>{esc(e.get("scd",""))}</td><td>{chip(e.get("data_owner"))}</td>'
                    f'<td>{reflinks(e.get("sources"))}</td><td>{pill(e.get("status"))}</td></tr>')
    return '<h3 id="cat-se">Conformed silver entities</h3>' + (
        '<table class="cat"><thead><tr><th>ID</th><th>Entity</th><th>Grain</th><th>Business key</th>'
        '<th>SCD</th><th>Owner</th><th>Sources</th><th>Status</th></tr></thead><tbody>'
        + ''.join(rows) + '</tbody></table>'), True


def sec_matrix(cat):
    facts = cat.get('facts', [])
    if not facts:
        return '', False
    cards = []
    for f in facts:
        dims = ' '.join(reflink(d) for d in f.get('conformed_dimensions', []))
        se = (f.get('source_silver_entities') or [None])[0]
        mrows = []
        for m in f.get('metrics', []):
            var = ', '.join(m.get('variations', []))
            mrows.append(f'<tr id="item-{att(m["id"])}"><td class="id">{esc(m["id"])}</td>'
                         f'<td><b>{esc(m.get("name",""))}</b><div class="muted">{esc(var)}</div></td>'
                         f'<td>{esc(m.get("definition",""))}</td><td>{reflinks(m.get("used_by_stories"))}</td>'
                         f'<td>{esc(m.get("placement",""))}</td><td>{chip(m.get("metric_owner"))}</td>'
                         f'<td>{pill(m.get("status"))}</td></tr>')
        cards.append(f'<div class="factcard"><div class="srchead"><b class="mono">{esc(f.get("name",""))}</b> '
                     f'<span class="muted">grain {esc(f.get("grain",""))}</span> · owner {chip(f.get("owner"))}</div>'
                     f'<div class="muted small" style="margin:5px 0">conformed dims: {dims}'
                     f'{(" · from "+reflink(se)) if se else ""}</div>'
                     '<table class="cat"><thead><tr><th>ID</th><th>Metric</th><th>Definition</th><th>Used by</th>'
                     '<th>Placement</th><th>Owner</th><th>Status</th></tr></thead><tbody>'
                     + ''.join(mrows) + '</tbody></table></div>')
    return '<h3 id="cat-matrix">Fact × Dimension × Metric matrix</h3>' + ''.join(cards), True


def sec_dims(cat):
    dims = cat.get('dimensions', [])
    if not dims:
        return '', False
    rows = []
    for d in dims:
        rows.append(f'<tr id="item-{att(d["id"])}"><td class="id">{esc(d["id"])}</td>'
                    f'<td><b>{esc(d.get("name",""))}</b></td><td>{esc(d.get("grain",""))}</td>'
                    f'<td>{esc(d.get("scd",""))}</td>'
                    f'<td>{reflink(d.get("source_silver_entity")) if d.get("source_silver_entity") else "—"}</td>'
                    f'<td>{chip(d.get("data_owner"))}</td><td>{pill(d.get("status"))}</td></tr>')
    return '<h3 id="cat-dim">Dimensions</h3>' + (
        '<table class="cat"><thead><tr><th>ID</th><th>Dimension</th><th>Grain</th><th>SCD</th>'
        '<th>Source SE</th><th>Owner</th><th>Status</th></tr></thead><tbody>'
        + ''.join(rows) + '</tbody></table>'), True


def sec_nfr(cat):
    nfrs = cat.get('nfrs', [])
    if not nfrs:
        return '', False
    rows = []
    for n in nfrs:
        rows.append(f'<tr id="item-{att(n["id"])}"><td class="id">{esc(n["id"])}</td>'
                    f'<td>{esc(n.get("category",""))}</td><td>{esc(n.get("requirement",""))}</td>'
                    f'<td><b>{esc(n.get("target",""))}</b></td><td>{chip(n.get("owner"))}</td>'
                    f'<td>{pill(n.get("status"))}</td></tr>')
    return '<h3 id="cat-nfr">Non-functional requirements</h3>' + (
        '<table class="cat"><thead><tr><th>ID</th><th>Category</th><th>Requirement</th><th>Target</th>'
        '<th>Owner</th><th>Status</th></tr></thead><tbody>' + ''.join(rows) + '</tbody></table>'), True


def sec_oq(cat):
    oqs = cat.get('open_questions', [])
    if not oqs:
        return '', False
    cards = []
    for o in oqs:
        contra = 'CONTRADICTION' in (o.get('question', '') or '').upper()
        q = o.get('question', '')
        qhtml = (icon('alert', 12) + ' ' + esc(q)) if contra else esc(q)
        owner = chip(o.get('owner')) if o.get('owner') else ''
        resolve = (f'<span class="muted small">→ resolve in {esc(o.get("phase_to_resolve_in"))}</span>'
                   if o.get('phase_to_resolve_in') else '')
        cards.append(f'<div class="oq {"contra" if contra else ""}" id="item-{att(o["id"])}">'
                     f'<div class="oqtop"><span class="id">{esc(o["id"])}</span>{pill(o.get("status"))}{resolve}{owner}</div>'
                     f'<div class="qtext">{qhtml}</div>'
                     f'<div class="muted small">surfaced from: {esc(o.get("surfaced_from",""))}</div></div>')
    return '<h3 id="cat-oq">Open questions &amp; contradictions</h3>' + ''.join(cards), True


def sec_decisions(cat):
    decs = cat.get('decision_log_index', [])
    if not decs:
        return '', False
    rows = []
    for d in decs:
        rows.append(f'<tr id="item-{att(d["id"])}"><td class="id">{esc(d["id"])}</td>'
                    f'<td><b>{esc(d.get("title",""))}</b></td><td>{pill(d.get("status"))}</td>'
                    f'<td>{esc(d.get("date_decided","—"))}</td><td>{esc(d.get("approver","—"))}</td>'
                    f'<td>{esc(d.get("evidence","—") if d.get("evidence") else "—")}</td>'
                    f'<td>{reflinks(d.get("affects"))}</td></tr>')
    return '<h3 id="cat-dec">Decision log</h3>' + (
        '<table class="cat"><thead><tr><th>ID</th><th>Decision</th><th>Status</th><th>Decided</th>'
        '<th>Approver</th><th>Evidence</th><th>Affects</th></tr></thead><tbody>'
        + ''.join(rows) + '</tbody></table>'), True


def sec_questionnaire(q):
    if not q:
        return '', False
    answers = q.get('answers', {})
    if not answers:
        return '', False
    rows = ''.join(f'<tr><td class="id">{esc(k)}</td><td>{esc(v)}</td></tr>' for k, v in answers.items())
    sub = q.get('submitted_by', '')
    on = q.get('submitted_on', '')
    h = '<h3 id="cat-resp">Logged questionnaire response</h3>'
    return h + (f'<p class="muted small">Submitted by {esc(sub)} on {esc(on)}.</p>'
                '<table class="cat"><thead><tr><th>Q-ID</th><th>Answer</th></tr></thead><tbody>'
                + rows + '</tbody></table>'), True


# ---------------------------------------------------------------- assembly
NAV_META = {
    'cat-conceptual': ('map', 'Conceptual model'),
    'cat-logical':    ('network', 'Logical model'),
    'cat-uc':         ('target', 'Use cases'),
    'cat-us':         ('edit', 'User stories'),
    'cat-src':        ('database', 'Source systems'),
    'cat-dq':         ('alert', 'Data-quality'),
    'cat-se':         ('layers', 'Silver entities'),
    'cat-matrix':     ('chart', 'Fact × Dim × Metric'),
    'cat-dim':        ('compass', 'Dimensions'),
    'cat-nfr':        ('lock', 'Non-functional'),
    'cat-oq':         ('help', 'Open questions'),
    'cat-dec':        ('check-circle', 'Decision log'),
    'cat-resp':       ('file-text', 'Questionnaire'),
}
SECTION_ORDER = ['cat-conceptual', 'cat-logical', 'cat-uc', 'cat-us', 'cat-src', 'cat-dq',
                 'cat-se', 'cat-matrix', 'cat-dim', 'cat-nfr', 'cat-oq', 'cat-dec', 'cat-resp']


def load_yaml(path):
    import yaml
    with open(path) as f:
        return yaml.safe_load(f)


def load_questionnaire(path):
    if not path or not os.path.exists(path):
        return None
    import yaml
    txt = open(path).read()
    if txt.startswith('---'):
        end = txt.find('\n---', 3)
        fm = txt[3:end] if end > 0 else txt[3:]
        return yaml.safe_load(fm)
    return yaml.safe_load(txt)


def render(catalog_path, questionnaire_path=None, out_path=None,
           asset_prefix='../brand', topbar='', back_href='../agent-showcase/index.html',
           back_label='← Discovery Agent showcase'):
    cat = load_yaml(catalog_path)
    fm = cat.get('frontmatter', {})
    eng = fm.get('engagement', {})
    client = eng.get('client', 'Engagement')
    project = eng.get('project', '')
    phase = fm.get('phase', '')
    status = fm.get('status', '')
    quest = load_questionnaire(questionnaire_path)

    builders = {
        'cat-conceptual': lambda: sec_conceptual(cat),
        'cat-logical':    lambda: sec_logical(cat),
        'cat-uc':         lambda: sec_use_cases(cat),
        'cat-us':         lambda: sec_user_stories(cat),
        'cat-src':        lambda: sec_sources(cat),
        'cat-dq':         lambda: sec_dq(cat),
        'cat-se':         lambda: sec_silver(cat),
        'cat-matrix':     lambda: sec_matrix(cat),
        'cat-dim':        lambda: sec_dims(cat),
        'cat-nfr':        lambda: sec_nfr(cat),
        'cat-oq':         lambda: sec_oq(cat),
        'cat-dec':        lambda: sec_decisions(cat),
        'cat-resp':       lambda: sec_questionnaire(quest),
    }
    body_parts, nav_parts = [], []
    for sid in SECTION_ORDER:
        htmlchunk, present = builders[sid]()
        if not present:
            continue
        body_parts.append(htmlchunk)
        ic, lbl = NAV_META[sid]
        nav_parts.append(f'    <a href="#{sid}" data-sec="{sid}"><span class="ni">{icon(ic, 14)}</span>'
                         f'<span class="nl">{esc(lbl)}</span></a>')

    css = open(os.path.join(HERE, 'assets', 'explorer.css')).read()
    js = open(os.path.join(HERE, 'assets', 'explorer.js')).read()
    linked = fm.get('linked_questionnaire', '')
    note = ('rendered from the engagement <span class="mono">requirements-catalog.yaml</span> '
            '— click any <span class="reflink">ID</span> to follow a cross-reference')

    out_html = f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Requirements Catalogue — {esc(client)}</title>
<link rel="icon" href="{asset_prefix}/favicon.svg" type="image/svg+xml">
<link rel="stylesheet" href="{asset_prefix}/theme.css">
<style>
{css}</style>
</head>
<body>
{topbar}
<div class="top">
  <span class="eyebrow" style="border:none;padding:0">Requirements Catalogue</span>
  <span class="ttl">{esc(client)}</span>
  <span class="eng">{(" — " + esc(project)) if project else ""}</span>
  <span class="spacer"></span>
  <a class="back" href="{back_href}">{back_label}</a>
</div>

<div class="subbar">
  <span class="stat" id="totItems">Catalogue</span>
  <span class="muted">·</span>
  <span>phase {pill(phase) if phase else ""}</span>
  {pill(status) if status else ""}
  <span class="muted">·</span>
  <span class="muted small">{note}</span>
</div>

<div class="layout">
  <aside>
    <div class="search">
      <span class="ic">{icon('search', 13)}</span>
      <input id="q" type="search" placeholder="Filter items… (ID or text)" autocomplete="off" aria-label="Filter catalogue">
      <button class="clr" id="clr" title="clear" aria-label="clear">×</button>
    </div>
    <nav class="side" id="side">
{chr(10).join(nav_parts)}
    </nav>
    <p class="srchint">Tip: type <b>US</b>, <b>region</b>, or an owner's name to filter. The dashboard, diagrams and questionnaire are hidden while filtering.</p>
  </aside>

  <main>
    <div class="dash" id="dash" aria-label="Catalogue summary dashboard"></div>
    <div class="nores" id="nores">No catalogue items match — <a href="#" onclick="clearSearch();return false">clear the filter</a>.</div>
    <div class="catbody" id="catbody">
{''.join(body_parts)}
    </div>
  </main>
</div>

<button class="totop" id="totop" title="Back to top" aria-label="Back to top">{icon('arrow-up', 14)}</button>

<script>
{js}</script>
</body>
</html>
"""
    out_path = out_path or os.path.join(HERE, 'index.html')
    with open(out_path, 'w') as f:
        f.write(out_html)
    return out_path, len(out_html)


def main():
    ap = argparse.ArgumentParser(description='Render a requirements-catalog.yaml into the catalogue explorer.')
    ap.add_argument('catalog', nargs='?',
                    default=os.path.join(HERE, '..', '..', 'examples', 'engagements', 'meridian', 'requirements-catalog.yaml'),
                    help='path to requirements-catalog.yaml')
    ap.add_argument('--questionnaire', default=os.path.join(HERE, '..', '..', 'examples', 'engagements', 'meridian', 'intake', '2026-05-08-meridian-intake.md'),
                    help='optional questionnaire-responses file (.md/.yaml with answers)')
    ap.add_argument('--out', default=None, help='output html path (default: web/catalog-explorer/index.html)')
    a = ap.parse_args()
    out, n = render(a.catalog, a.questionnaire, a.out)
    print(f'wrote {out} ({n} bytes)')


if __name__ == '__main__':
    main()
