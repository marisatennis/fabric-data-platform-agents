"""Template scenario designer: ScenarioBrief → ScenarioSpec.

Deterministic expansion of the brief into the single ground truth. The
creative colour comes from the *brief* (the wizard collects real names,
metric phrasings and DQ stories from the user); this module contributes
structure: the table estate per product archetype, the quote bank, the
meetings/emails plan, decisions with evidence, contradictions, and the
golden catalogue items.

An LLM designer can later replace this class behind the same signature
(``design(brief) -> ScenarioSpec``) — the checker gate downstream is what
keeps any designer honest.
"""

from __future__ import annotations

from datetime import timedelta

from .schemas import (
    CatalogueItemSpec,
    ColumnSpec,
    DQPickBrief,
    EmailSpec,
    MeetingSpec,
    PlantedIssue,
    QuoteSpec,
    ScenarioBrief,
    ScenarioSpec,
    SpecContradiction,
    SpecDecision,
    TableSpec,
)

DEFAULT_VOCAB = {
    "site": "site", "item": "product", "actor": "customer",
    "event": "transaction", "event_line": "transaction line",
    "level": "on-hand level",
}

SITE_NAME_PARTS = ["North", "Central", "Riverside", "Eastgate", "Westpoint",
                   "Harbour", "Victoria", "Crown", "Park", "Junction",
                   "Meadow", "Highfield"]
UK_REGIONS = ["London", "North West", "Midlands", "Yorkshire & North East",
              "South West", "Scotland", "Wales", "South East"]


class Ids:
    """Sequential id dispenser: ids('UC') -> UC-001, UC-002, ..."""

    def __init__(self) -> None:
        self._n: dict[str, int] = {}

    def __call__(self, prefix: str, width: int = 3) -> str:
        self._n[prefix] = self._n.get(prefix, 0) + 1
        return f"{prefix}-{self._n[prefix]:0{width}d}"


def design(brief: ScenarioBrief) -> ScenarioSpec:
    vocab = {**DEFAULT_VOCAB, **brief.vocab}
    ids = Ids()
    slug = brief.engagement_key
    domain = brief.email_domain or f"{slug}.example.com"
    sp_base = f"https://deliverypartner.sharepoint.com/sites/{slug}/transcripts"

    people = {p.name: p for p in brief.people}
    facil_start = brief.start_date

    def owner(name: str) -> dict:
        p = people[name]
        mail = p.email or f"{name.lower().replace(' ', '.')}@{domain}"
        return {"name": p.name, "role": p.role, "email": mail}

    # ---- meetings & emails plan -------------------------------------------
    kickoff = MeetingSpec(
        key="kickoff", title="kickoff",
        meeting_date=facil_start + timedelta(days=1),
        attendees=[p.name for p in brief.people],
        filename=f"kickoff-{(facil_start + timedelta(days=1)).isoformat()}.vtt")
    review_date = facil_start + timedelta(days=15)
    review = MeetingSpec(
        key="review", title="design review", meeting_date=review_date,
        attendees=[p.name for p in brief.people],
        filename=f"design-review-{review_date.isoformat()}.vtt")
    meetings = [kickoff]
    if len(brief.products) > 1:
        dd_date = facil_start + timedelta(days=8)
        meetings.append(MeetingSpec(
            key="deepdive",
            title=f"{brief.products[1].title} deep-dive",
            meeting_date=dd_date,
            attendees=[brief.products[1].sponsor]
            + [s.business_owner for s in brief.systems][-2:],
            filename=f"deepdive-{dd_date.isoformat()}.vtt"))
    meetings.append(review)

    # a finance-flavoured approver for the primary metric, if one exists
    fin = next((p.name for p in brief.people
                if "financ" in p.role.lower() or "controller" in p.role.lower()),
               brief.products[0].sponsor)
    tech = next((p.name for p in brief.people
                 if any(k in p.role.lower() for k in ("it", "tech", "platform", "system"))),
                brief.systems[0].technical_owner)

    def mk_email(key: str, subject: str, day_offset: int, frm: str, to: str,
                 context: list[str]) -> EmailSpec:
        d = facil_start + timedelta(days=day_offset)
        return EmailSpec(
            key=key, subject=subject, sent_date=d, from_person=frm,
            to_person="Rachel Adams" if to == "facilitator" else to,
            cc=[brief.products[0].sponsor] if frm != brief.products[0].sponsor else [],
            message_id=f"<{slug.upper()}-{key.upper()}-{d.strftime('%Y%m%d')}-01@{domain}>",
            filename=f"{d.isoformat()}-{key}.eml", context_lines=context)

    emails = [
        mk_email("definitions", f"RE: {brief.products[0].metrics[0]} definition",
                 3, fin, "facilitator",
                 ["Confirming the definition we discussed at kickoff."]),
        mk_email("signoff", f"RE: {brief.project_name} - scope sign-off",
                 16, brief.products[0].sponsor, "facilitator",
                 ["I have read the one-pager and I am approving the scope."]),
    ]
    if brief.contradictions >= 2 and len(brief.products) > 1:
        emails.append(mk_email(
            "clarify", "Snapshot timing - in writing as promised", 9,
            brief.systems[-1].technical_owner, "facilitator",
            ["As promised in the session, in writing so you can cite it."]))

    # NOTE: "Rachel Adams" (Delivery Partner facilitator) sends nothing and owns nothing —
    # she exists only in transcripts. Add her implicitly to the people lookup
    # used by narrative; emails never come from her except as recipient.

    # ---- quote bank ---------------------------------------------------------
    quotes: list[QuoteSpec] = []

    def q(channel: str, where: str, speaker: str, text: str) -> str:
        qid = ids("QB")
        quotes.append(QuoteSpec(
            quote_id=qid, channel=channel,
            meeting=where if channel == "meeting" else None,
            email=where if channel == "email" else None,
            speaker=speaker, text=text))
        return qid

    items: list[CatalogueItemSpec] = []
    planted: list[PlantedIssue] = []
    decisions: list[SpecDecision] = []
    contradictions: list[SpecContradiction] = []
    qa: dict[str, str] = {}

    # ---- use cases + stories + metrics --------------------------------------
    metric_ids: dict[str, str] = {}
    fact_of_product: dict[str, str] = {}
    uc_of_product: dict[str, str] = {}

    for pi, prod in enumerate(brief.products):
        uc_id = ids("UC")
        uc_of_product[prod.key] = uc_id
        meeting_key = "deepdive" if (pi == 1 and any(m.key == "deepdive" for m in meetings)) else "kickoff"
        uq = q("meeting", meeting_key, prod.sponsor,
               f"What we actually need is {prod.success_criterion} — "
               f"that is {prod.title.lower()} in one sentence.")
        items.append(CatalogueItemSpec(
            item_id=uc_id, kind="use_case",
            payload={"id": uc_id, "title": prod.title,
                     "audience": f"{people[prod.sponsor].role} and their team",
                     "sponsor": owner(prod.sponsor),
                     "success_criteria": prod.success_criterion,
                     "status": "approved"},
            quote_ids=[uq], q_refs=["Q2.2"] if pi == 0 else ["Q2.3"]))

        fact_name = ("f_" + vocab["event_line"].replace(" ", "_")
                     if prod.shape == "event_stream"
                     else "f_" + vocab["level"].replace(" ", "_").replace("-", "_") + "_snapshot")
        fact_of_product[prod.key] = fact_name

        for mi, metric in enumerate(prod.metrics):
            m_id = ids("M")
            metric_ids[f"{prod.key}:{metric}"] = m_id
            us_id = ids("US")
            sq = q("meeting", meeting_key, prod.sponsor,
                   f"I want {metric} in the {prod.title.lower()} view, "
                   f"and I want to trust it without checking a spreadsheet.")
            items.append(CatalogueItemSpec(
                item_id=us_id, kind="user_story",
                payload={"id": us_id,
                         "story": f"As the {people[prod.sponsor].role} I want "
                                  f"{metric} so that {prod.success_criterion}",
                         "use_case": uc_id, "owner": owner(prod.sponsor),
                         "linked_metrics": [m_id], "status": "confirmed"},
                quote_ids=[sq]))
            items.append(CatalogueItemSpec(
                item_id=m_id, kind="metric",
                payload={"id": m_id, "name": metric, "fact": fact_name,
                         "definition": f"{metric} at the {fact_name} grain "
                                       "(definition confirmed in writing — see citations)",
                         "used_by_stories": [us_id],
                         "metric_owner": owner(fin if mi == 0 and pi == 0 else prod.sponsor),
                         "status": "approved" if (mi == 0 and pi == 0) else "confirmed"},
                quote_ids=[sq]))

    # primary metric definition decision, approved by email
    prime_metric = brief.products[0].metrics[0]
    approve_q = q("email", "definitions", fin,
                  f"Consider the {prime_metric} definition approved from a "
                  "finance standpoint.")
    d1 = ids("D", 4)
    decisions.append(SpecDecision(
        dec_id=d1, title=f"{prime_metric} definition confirmed by finance",
        proposer=brief.products[0].sponsor, approver=fin,
        approver_role="business",
        date_proposed=kickoff.meeting_date, date_decided=facil_start + timedelta(days=3),
        evidence_quotes=[approve_q],
        affects=[metric_ids[f"{brief.products[0].key}:{prime_metric}"]],
        context=f"The {prime_metric} number drives decisions; the definition "
                "must match the management accounts.",
        consequences="The build implements the confirmed definition; variants "
                     "must not silently diverge."))
    m0 = next(i for i in items
              if i.item_id == metric_ids[f"{brief.products[0].key}:{prime_metric}"])
    m0.quote_ids.append(approve_q)

    # ---- source systems -----------------------------------------------------
    src_of_system: dict[str, str] = {}
    for si, sys_ in enumerate(brief.systems, start=1):
        s_id = ids("S")
        src_of_system[sys_.key] = s_id
        sq = q("meeting", "kickoff", sys_.technical_owner,
               f"{sys_.name} can give you a {sys_.refresh_cadence} extract — "
               "that is the system of record for this data.")
        qa[f"Q4.1 (S-{si})"] = f"{sys_.name}" + (f" ({sys_.vendor})" if sys_.vendor else "")
        qa[f"Q4.2 (S-{si})"] = f"{sys_.business_owner}, {people[sys_.business_owner].role}"
        qa[f"Q4.5 (S-{si})"] = sys_.refresh_cadence
        qa[f"Q4.8 (S-{si})"] = "Yes" if sys_.contains_pii else "No"
        stories = [p.story for p in brief.dq_picks if p.system == sys_.key]
        if stories:
            qa[f"Q4.9 (S-{si})"] = "; ".join(stories)
        items.append(CatalogueItemSpec(
            item_id=s_id, kind="source",
            payload={"id": s_id, "name": sys_.name, "vendor": sys_.vendor,
                     "business_owner": owner(sys_.business_owner),
                     "technical_owner": owner(sys_.technical_owner),
                     "data_owner": owner(sys_.business_owner),
                     "refresh_cadence": sys_.refresh_cadence,
                     "contains_pii": sys_.contains_pii,
                     "data_classification": "confidential" if sys_.contains_pii else "internal",
                     "status": "approved"},
            quote_ids=[sq], q_refs=[f"Q4.1 (S-{si})"]))

    # ---- table estate per archetype -----------------------------------------
    sysA = brief.systems[0].key
    sys_item = next((s.key for s in brief.systems
                     if any(k in s.key for k in ("master", "pim", "product", "policy"))),
                    brief.systems[min(1, len(brief.systems) - 1)].key)
    sys_site = next((s.key for s in brief.systems
                     if any(k in s.key for k in ("site", "store", "branch", "estate"))),
                    sys_item)
    sys_snap = next((s.key for s in brief.systems
                     if any(k in s.key for k in ("inventory", "stock", "wms", "level"))),
                    brief.systems[-1].key)

    site = vocab["site"].replace(" ", "_")
    item = vocab["item"].replace(" ", "_")
    actor = vocab["actor"].replace(" ", "_")
    event = vocab["event"].replace(" ", "_")

    n_sites = 8
    site_rows = [{f"{site}_id": f"ST-{1000 + i}",
                  f"{site}_name": f"{brief.client_name.split()[0]} {SITE_NAME_PARTS[i]}",
                  "region": UK_REGIONS[i % len(UK_REGIONS)]}
                 for i in range(n_sites)]
    tables: list[TableSpec] = [
        TableSpec(system=sys_site, name=f"{site}s", kind="reference", rows=n_sites,
                  preset_rows=site_rows,
                  columns=[
                      ColumnSpec(name=f"{site}_id", gen="constant", is_key=True),
                      ColumnSpec(name=f"{site}_name", gen="constant"),
                      ColumnSpec(name="region", gen="constant"),
                      ColumnSpec(name="open_date", gen="date",
                                 params={"lo": "2012-01-01", "hi": "2025-09-30"}),
                  ]),
        TableSpec(system=sys_item, name=f"{item}s", kind="reference", rows=40,
                  columns=[
                      ColumnSpec(name=f"{item}_id", gen="id_seq",
                                 params={"prefix": "KP-", "start": 2000}, is_key=True),
                      ColumnSpec(name=f"{item}_name", gen="name",
                                 params={"words": [["Standard", "Plus", "Premier",
                                                    "Essential", "Signature"],
                                                   [vocab["item"].title()]]}),
                      ColumnSpec(name="category", gen="choice",
                                 params={"options": ["A", "B", "C", "D"]}),
                      ColumnSpec(name="unit_value", gen="money", params={"lo": 5, "hi": 90}),
                      ColumnSpec(name="updated_at", gen="constant",
                                 params={"value": "2026-02-03"}),
                  ]),
    ]

    has_event = any(p.shape == "event_stream" for p in brief.products)
    has_snap = any(p.shape == "periodic_snapshot" for p in brief.products)

    if has_event:
        window_lo = (facil_start - timedelta(days=28)).isoformat()
        window_hi = (facil_start + timedelta(days=13)).isoformat()
        tables += [
            TableSpec(system=sysA, name=f"{actor}s", kind="reference", rows=80,
                      columns=[
                          ColumnSpec(name=f"{actor}_id", gen="id_seq",
                                     params={"prefix": "CU-", "start": 10000}, is_key=True),
                          ColumnSpec(name=f"{actor}_name", gen="name",
                                     params={"bank": "person"}),
                          ColumnSpec(name="email", gen="email",
                                     params={"from_col": f"{actor}_name"}),
                          ColumnSpec(name="membership_id", gen="id_seq",
                                     params={"prefix": "MEM-", "start": 40000}),
                      ]),
            TableSpec(system=sysA, name=f"{event}s", kind="event_header",
                      rows=brief.scale_rows // 2, grain=[window_lo, window_hi],
                      columns=[
                          ColumnSpec(name=f"{event}_id", gen="id_seq",
                                     params={"prefix": "E-", "start": 100000}, is_key=True),
                          ColumnSpec(name=f"{event}_datetime", gen="event_datetime"),
                          ColumnSpec(name=f"{site}_id", gen="fk",
                                     params={"target": f"{site}s.{site}_id"}),
                          ColumnSpec(name="channel", gen="choice",
                                     params={"options": ["site", "online"],
                                             "weights": [60, 40]}),
                          ColumnSpec(name=f"{actor}_id", gen="fk",
                                     params={"target": f"{actor}s.{actor}_id"}),
                          ColumnSpec(name="status", gen="constant",
                                     params={"value": "completed"}),
                      ]),
            TableSpec(system=sysA, name=f"{event}_lines", kind="event_line",
                      columns=[
                          ColumnSpec(name="line_id", gen="id_seq",
                                     params={"prefix": "L-", "start": 500000}, is_key=True),
                          ColumnSpec(name=f"{event}_id", gen="parent_fk"),
                          ColumnSpec(name=f"{item}_id", gen="fk",
                                     params={"target": f"{item}s.{item}_id"}),
                          ColumnSpec(name="quantity", gen="int_qty",
                                     params={"lo": 1, "hi": 3}),
                          ColumnSpec(name="unit_amount", gen="money",
                                     params={"lo": 5, "hi": 90}),
                      ]),
        ]
    if has_snap:
        tables += [
            TableSpec(system=sys_snap, name=f"{item}_levels_daily", kind="snapshot",
                      rows=15,  # ranged item cap
                      grain=[f"{site}_id", f"{item}_id", "snapshot_date", "qty_level"],
                      columns=[
                          ColumnSpec(name="snapshot_date", gen="constant"),
                          ColumnSpec(name=f"{site}_id", gen="fk",
                                     params={"target": f"{site}s.{site}_id"}),
                          ColumnSpec(name=f"{item}_id", gen="fk",
                                     params={"target": f"{item}s.{item}_id"}),
                          ColumnSpec(name="qty_level", gen="constant"),
                      ]),
            TableSpec(system=sys_snap, name="movements", kind="movement", rows=80,
                      columns=[
                          ColumnSpec(name="movement_id", gen="id_seq",
                                     params={"prefix": "R-", "start": 70000}, is_key=True),
                          ColumnSpec(name=f"{site}_id", gen="fk",
                                     params={"target": f"{site}s.{site}_id"}),
                          ColumnSpec(name=f"{item}_id", gen="fk",
                                     params={"target": f"{item}s.{item}_id"}),
                          ColumnSpec(name="movement_date", gen="movement_date"),
                          ColumnSpec(name="qty_moved", gen="int_qty",
                                     params={"lo": 12, "hi": 48}),
                      ]),
        ]

    # ---- planted DQ issues ---------------------------------------------------
    def default_target(pick: DQPickBrief) -> tuple[str, str | None, dict]:
        if pick.kind == "orphan_child_fk":
            return (f"{event}_lines", f"{item}_id",
                    {"parent_table": f"{item}s", "parent_key": f"{item}_id"})
        if pick.kind == "stale_reference":
            facts = []
            if has_event:
                facts.append([f"{event}s", f"{site}_id"])
            if has_snap:
                facts.append([f"{item}_levels_daily", f"{site}_id"])
            return (f"{site}s", None,
                    {"master_table": f"{site}s", "master_key": f"{site}_id",
                     "fact_tables": facts})
        if pick.kind == "duplicate_natural_key":
            return (f"{item}s", None,
                    {"key_column": f"{item}_id", "diff_column": "unit_value",
                     "dup_count": 3, "stale_stamp": "2026-01-15"})
        if pick.kind == "null_rate":
            return (f"{event}s", f"{actor}_id",
                    {"rate": 0.4, "scope_column": "channel", "scope_value": "online"})
        if pick.kind == "sparse_column":
            return (f"{actor}s", "membership_id", {"rate": 0.75})
        if pick.kind == "negative_values":
            return (f"{item}_levels_daily", "qty_level",
                    {"scope_column": f"{site}_id",
                     "scope_value": site_rows[-2][f"{site}_id"], "min_rows": 8})
        if pick.kind == "missing_partition":
            return (f"{item}_levels_daily", "qty_level",
                    {"scope_column": f"{site}_id", "date_column": "snapshot_date"})
        raise ValueError(pick.kind)

    table_names = {t.name for t in tables}
    for pick in brief.dq_picks:
        table, column, signature = default_target(pick)
        if table not in table_names:
            raise ValueError(
                f"dq pick {pick.kind!r} needs table {table!r} which this "
                f"product mix does not generate — adjust products or picks")
        dq_id = ids("DQ")
        planted.append(PlantedIssue(
            dq_id=dq_id, kind=pick.kind, system=pick.system, table=table,
            column=column, story=pick.story, severity=pick.severity,
            signature=signature))
        teller = people[brief.systems[0].business_owner].name \
            if pick.system == sysA else \
            next(s.business_owner for s in brief.systems if s.key == pick.system)
        dqq = q("meeting", "kickoff", teller,
                f"Fair warning on the data — {pick.story}. Nobody has cleaned "
                "that up and you will find it in the extract.")
        items.append(CatalogueItemSpec(
            item_id=dq_id, kind="dq",
            payload={"id": dq_id, "source_id": src_of_system[pick.system],
                     "issue": pick.story, "severity": pick.severity,
                     "owner": owner(teller),
                     "remediation": "Quantify via profiling; handle per the "
                                    "silver-layer rule agreed at design review",
                     "status": "open"},
            quote_ids=[dqq]))

    # ---- contradictions -------------------------------------------------------
    if brief.contradictions >= 1:
        met = brief.products[0].metrics[0]
        sp_a = brief.products[0].sponsor
        sp_b = next((p.name for p in brief.people if p.name != sp_a), sp_a)
        qa_id = q("meeting", "kickoff", sp_b,
                  f"Our rule is simple — {met} counts everything, no exclusions. "
                  "Keep it simple.")
        qb_id = q("meeting", "review", sp_a,
                  f"Hang on — {met} has always excluded the exceptional cases, "
                  "that is how the board sees it. We need one definition.")
        res_q = q("meeting", "review", sp_a,
                  "Agreed, write that down as the definition. I do not want "
                  "this reopened every quarter.")
        d2 = ids("D", 4)
        oq1 = ids("OQ")
        decisions.append(SpecDecision(
            dec_id=d2, title=f"Single agreed definition of {met} (exclusions included)",
            proposer=sp_b, approver=sp_a, approver_role="business",
            date_proposed=kickoff.meeting_date, date_decided=review_date,
            evidence_quotes=[res_q],
            affects=[metric_ids[f"{brief.products[0].key}:{met}"]],
            context="Two definitions were in play (see the contradiction record).",
            consequences="The catalogue carries one definition; the kickoff-era "
                         "story is superseded."))
        contradictions.append(SpecContradiction(
            oq_id=oq1, question=f"Which {met} definition applies — no exclusions "
            "(kickoff) or with exclusions (design review)?",
            quote_a=qa_id, quote_b=qb_id, resolved_by=d2))
    if brief.contradictions >= 2 and any(e.key == "clarify" for e in emails):
        towner = brief.systems[-1].technical_owner
        sp = next(p.sponsor for p in brief.products[1:2]) if len(brief.products) > 1 \
            else brief.products[0].sponsor
        qa2 = q("meeting", "deepdive" if any(m.key == "deepdive" for m in meetings) else "kickoff",
                sp, "So the overnight number is this morning's opening position, "
                    "correct? That is what my team assumes.")
        qb2 = q("email", "clarify", towner,
                "The overnight snapshot is the closing position of the previous "
                "trading day. It is not the morning opening position.")
        contradictions.append(SpecContradiction(
            oq_id=ids("OQ"),
            question="Is the overnight snapshot the morning opening position or "
                     "the previous day's close? (resolved in writing)",
            quote_a=qa2, quote_b=qb2, resolved_by=None))
    if brief.contradictions >= 3:
        a = q("meeting", "kickoff", brief.systems[0].business_owner,
              "Three years of history is plenty for anything we report on.")
        b = q("meeting", "review", brief.products[-1].sponsor,
              "We need seven years of history — the auditors will ask for it.")
        contradictions.append(SpecContradiction(
            oq_id=ids("OQ"),
            question="History depth: three years (kickoff) vs seven years "
                     "(design review) — unresolved.",
            quote_a=a, quote_b=b, resolved_by=None))

    for c in contradictions:
        items.append(CatalogueItemSpec(
            item_id=c.oq_id, kind="open_question",
            payload={"id": c.oq_id, "question": c.question,
                     "surfaced_from": f"quotes {c.quote_a} vs {c.quote_b} "
                                      "(see transcripts/emails)",
                     "phase_to_resolve_in": "design_refinement",
                     "status": "resolved" if c.resolved_by else "open"}))

    # ---- silver entities, dims, facts -----------------------------------------
    def silver(name: str, grain: str, keys: list[str], scd: str, sys_key: str,
               dedup: str | None = None) -> str:
        se_id = ids("SE")
        items.append(CatalogueItemSpec(
            item_id=se_id, kind="silver",
            payload={"id": se_id, "name": name, "grain": grain,
                     "business_key": keys, "scd": scd,
                     **({"dedup_rule": dedup} if dedup else {}),
                     "data_owner": owner(next(s.business_owner for s in brief.systems
                                              if s.key == sys_key)),
                     "sources": [src_of_system[sys_key]], "status": "confirmed"},
            q_refs=[f"Q4.1 (S-{[s.key for s in brief.systems].index(sys_key) + 1})"]))
        return se_id

    dedup_rule = None
    if any(p.kind == "duplicate_natural_key" for p in planted):
        dedup_rule = f"on duplicate {item}_id keep the row with the latest updated_at"
    se_site = silver(site, f"one row per {vocab['site']}", [f"{site}_id"], "scd1", sys_site)
    se_item = silver(item, f"one row per {vocab['item']} per validity period",
                     [f"{item}_id"], "scd2", sys_item, dedup=dedup_rule)
    se_facts: dict[str, str] = {}
    if has_event:
        se_facts["event"] = silver(f"{event}_line", f"one row per {vocab['event_line']}",
                                   ["line_id"], "none", sysA)
        silver(actor, f"one row per {vocab['actor']} (plus UNKNOWN member)",
               [f"{actor}_id"], "scd1", sysA)
    if has_snap:
        se_facts["snap"] = silver(f"{item}_level_snapshot",
                                  f"one row per {vocab['site']} per {vocab['item']} per day",
                                  [f"{site}_id", f"{item}_id", "snapshot_date"],
                                  "none", sys_snap)

    scd2_q = q("meeting", "review", tech,
               f"Keep the full history as type two on the {vocab['item']} "
               "dimension — the source overwrites in place so the platform has to.")
    d3 = ids("D", 4)
    decisions.append(SpecDecision(
        dec_id=d3, title=f"{vocab['item'].title()} history kept as SCD2 on the platform",
        proposer=tech, approver=tech, approver_role="technical",
        date_proposed=kickoff.meeting_date, date_decided=review_date,
        evidence_quotes=[scd2_q], affects=[se_item],
        context="The source system overwrites attributes in place.",
        consequences="SCD2 audit columns on the item dimension; facts resolve "
                     "FKs against the row valid at event date."))

    dim_defs = [(f"d_{site}", vocab["site"], "scd1", se_site),
                (f"d_{item}", vocab["item"], "scd2", se_item),
                ("d_date", "calendar day", "none", None)]
    if has_event:
        dim_defs.insert(2, (f"d_{actor}", vocab["actor"], "scd1", None))
        dim_defs.insert(3, ("d_channel", "channel", "none", None))
    conformed_q = q("meeting", "review", brief.products[0].sponsor,
                    "The numbers in every view have to come from the same "
                    f"{vocab['site']} and {vocab['item']} tables — one version "
                    "of the truth or this project has failed.")
    for dname, dgrain, dscd, dse in dim_defs:
        did = ids("DIM")
        items.append(CatalogueItemSpec(
            item_id=did, kind="dimension",
            payload={"id": f"D-{did.split('-')[1]}", "name": dname, "grain": dgrain,
                     "scd": dscd,
                     **({"source_silver_entity": dse} if dse else {}),
                     "data_owner": owner(brief.products[0].sponsor),
                     "status": "approved"},
            quote_ids=[conformed_q]))

    shared_dims = [f"d_{site}", f"d_{item}", "d_date"]
    if has_event:
        items.append(CatalogueItemSpec(
            item_id=fact_of_product[brief.products[0].key], kind="fact",
            payload={"name": fact_of_product[brief.products[0].key],
                     "grain": f"one row per {vocab['event_line']} (transaction fact)",
                     "source_silver_entities": [se_facts["event"]],
                     "conformed_dimensions": shared_dims + [f"d_{actor}", "d_channel"],
                     "owner": owner(brief.products[0].sponsor)}))
    if has_snap:
        snap_prod = next(p for p in brief.products if p.shape == "periodic_snapshot")
        items.append(CatalogueItemSpec(
            item_id=fact_of_product[snap_prod.key], kind="fact",
            payload={"name": fact_of_product[snap_prod.key],
                     "grain": f"one row per {vocab['site']} per {vocab['item']} "
                              "per day (periodic snapshot fact)",
                     "source_silver_entities": [se_facts["snap"]],
                     "conformed_dimensions": shared_dims,
                     "owner": owner(snap_prod.sponsor)}))

    # ---- NFRs ------------------------------------------------------------------
    sla_q = q("meeting", "kickoff", brief.products[0].sponsor,
              "Timing matters more than anything — the numbers need to be "
              "there before the working day starts or the whole thing is pointless.")
    res_q2 = q("meeting", "kickoff", tech,
               "One hard constraint from my side — the data stays in the UK, "
               "that is non-negotiable for legal.")
    for nfr_payload, nq, refs in [
        ({"category": "SLA", "requirement": brief.products[0].success_criterion,
          "target": "99% of periods", "owner": owner(brief.products[0].sponsor),
          "status": "approved"}, sla_q, ["Q7.1"]),
        ({"category": "Data residency", "requirement": "All data remains in the UK",
          "target": "UK South only", "owner": owner(tech),
          "status": "approved"}, res_q2, ["Q6.2"]),
    ]:
        nid = ids("NFR")
        items.append(CatalogueItemSpec(item_id=nid, kind="nfr",
                                       payload={"id": nid, **nfr_payload},
                                       quote_ids=[nq], q_refs=refs))

    # ---- questionnaire scaffold --------------------------------------------------
    qa.update({
        "Q1.1": f"{brief.products[0].sponsor}, "
                f"{people[brief.products[0].sponsor].role}",
        "Q1.5": f"{tech}, {people[tech].role} (technical approver)",
        "Q1.6": f"{brief.products[0].sponsor} (business approver)",
        "Q2.2": brief.products[0].success_criterion,
        "Q2.3": "; ".join(p.title for p in brief.products),
        "Q6.2": "All data must remain in the UK (UK South)",
        "Q7.1": brief.products[0].success_criterion,
    })

    return ScenarioSpec(
        brief=brief, email_domain=domain, sharepoint_base=sp_base,
        meetings=meetings, emails=emails, quotes=quotes, tables=tables,
        planted=planted, decisions=decisions, contradictions=contradictions,
        items=items, questionnaire_answers=qa)
