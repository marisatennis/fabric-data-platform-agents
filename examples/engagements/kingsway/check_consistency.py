"""Consistency checker for the Kingsway engagement fixture.

Proves the fixture's internal ground truth actually holds:

1. schemas   — golden catalogue + ADRs + questionnaire validate against
               discovery/schemas; transcripts/emails parse with the
               discovery normalizers.
2. citations — every transcript citation resolves to a real cue at that
               timestamp whose text contains the quote verbatim; every email
               citation's quote appears in the cited message body; every
               questionnaire ref exists as an answer key.
3. data      — every planted DQ issue in source-data/ is present with the
               exact signature documented in planted-dq-issues.md.
4. links     — every cross-reference (linked_sources/metrics/decisions,
               affects, use_case, source_silver_entity) points at an ID that
               exists.

Run from the repo root:
    python examples/engagements/kingsway/check_consistency.py
Exit code 0 = fixture consistent.
"""

from __future__ import annotations

import csv
import re
import sys
from pathlib import Path

import yaml

HERE = Path(__file__).parent
REPO = HERE.parents[2]
sys.path.insert(0, str(REPO / "src"))

from data_platform_agents.discovery.normalizers import email as email_norm  # noqa: E402
from data_platform_agents.discovery.normalizers import transcript as vtt  # noqa: E402
from data_platform_agents.discovery.schemas.catalog import RequirementsCatalog  # noqa: E402
from data_platform_agents.discovery.schemas.decision import DecisionRecord  # noqa: E402
from data_platform_agents.discovery.schemas.questionnaire import QuestionnaireResponse  # noqa: E402

FAILURES: list[str] = []


def check(ok: bool, msg: str) -> None:
    print(("  ok  " if ok else "  FAIL") + " " + msg)
    if not ok:
        FAILURES.append(msg)


def frontmatter(path: Path) -> dict:
    return yaml.safe_load(path.read_text().split("---")[1])


def norm_ws(s: str) -> str:
    return re.sub(r"\s+", " ", s).strip()


# ---- 1. schemas ------------------------------------------------------------
print("== schemas ==")

catalog = RequirementsCatalog.model_validate(
    yaml.safe_load((HERE / "expected/requirements-catalog.yaml").read_text())
)
check(True, "expected/requirements-catalog.yaml validates (RequirementsCatalog)")

decisions = {}
for f in sorted((HERE / "expected/decisions").glob("D-*.md")):
    rec = DecisionRecord.model_validate(frontmatter(f))
    decisions[rec.id] = rec
    check(True, f"{f.name} validates (DecisionRecord, status={rec.status})")

q = QuestionnaireResponse.model_validate(
    frontmatter(HERE / "discovery-inputs/intake/2026-06-10-kingsway-intake.md")
)
check(True, f"intake questionnaire validates ({len(q.answers)} answers)")

references = {}  # document_id -> text
ref_dir = HERE / "discovery-inputs/references"
if ref_dir.exists():
    for f in sorted(ref_dir.glob("*.md")):
        references[f.stem] = f.read_text()
        check(True, f"{f.name} present (reference doc)")

transcripts = {}  # url -> NormalizedTranscript
for f in sorted((HERE / "discovery-inputs/transcripts").glob("*.vtt")):
    t = vtt.parse_file(f)
    url = f"https://kpmguk.sharepoint.com/sites/kingsway/transcripts/{f.name}"
    transcripts[url] = t
    check(len(t.turns) > 10, f"{f.name} parses ({len(t.turns)} turns)")

emails = {}  # message_id -> NormalizedEmail
for f in sorted((HERE / "discovery-inputs/emails").glob("*.eml")):
    m = email_norm.parse_file(f)
    emails[m.message_id] = m
    check(True, f"{f.name} parses ({m.message_id})")

# ---- 2. citations ----------------------------------------------------------
print("== citations ==")


def iter_cited(obj, owner: str):
    """Yield (owner_label, citation) for every SourceCitation in the catalog."""
    for c in getattr(obj, "source", None) or []:
        yield owner, c


cited = []
for group in (catalog.use_cases, catalog.user_stories, catalog.sources,
              catalog.data_quality_findings, catalog.silver_entities,
              catalog.dimensions, catalog.nfrs):
    for item in group:
        cited.extend(iter_cited(item, item.id))
for fact in catalog.facts:
    for metric in fact.metrics:
        cited.extend(iter_cited(metric, metric.id))

n_t = n_e = n_q = n_r = 0
for owner, c in cited:
    if c.type == "transcript":
        n_t += 1
        t = transcripts.get(c.sharepoint_url)
        if t is None:
            check(False, f"{owner}: unknown transcript {c.sharepoint_url}")
            continue
        turns = [u for u in t.turns if u.start.startswith(c.timestamp)]
        if not turns:
            check(False, f"{owner}: no cue at {c.timestamp} in {c.sharepoint_url.rsplit('/',1)[-1]}")
            continue
        if not any(norm_ws(c.quote) in norm_ws(u.text) for u in turns):
            check(False, f"{owner}: quote not in cue @{c.timestamp}: {c.quote[:60]!r}")
    elif c.type == "email":
        n_e += 1
        m = emails.get(c.message_id)
        if m is None:
            check(False, f"{owner}: unknown email {c.message_id}")
            continue
        if norm_ws(c.quote) not in norm_ws(m.body_text):
            check(False, f"{owner}: quote not in email body: {c.quote[:60]!r}")
    elif c.type == "questionnaire":
        n_q += 1
        if c.ref not in q.answers:
            check(False, f"{owner}: questionnaire ref {c.ref} not an answer key")
    elif c.type == "reference":
        n_r += 1
        doc = references.get(c.document_id)
        if doc is None:
            check(False, f"{owner}: unknown reference doc {c.document_id}")
            continue
        if norm_ws(c.quote) not in norm_ws(doc):
            check(False, f"{owner}: quote not in reference doc: {c.quote[:60]!r}")
check(not FAILURES, f"all catalogue citations verify ({n_t} transcript, {n_e} email, "
      f"{n_q} questionnaire, {n_r} reference)")

# decision approval evidence
for rec in decisions.values():
    for ev in rec.approval_evidence:
        if ev.type == "meeting":
            url = ev.sharepoint_url
            t = transcripts.get(url)
            ok = t is not None and any(
                u.start.startswith(ev.timestamp) and norm_ws(ev.quote) in norm_ws(u.text)
                and u.speaker == ev.speaker
                for u in t.turns)
            check(ok, f"{rec.id} meeting evidence @{ev.timestamp} by {ev.speaker}")
        elif ev.type == "email":
            m = emails.get(ev.message_id)
            ok = m is not None and norm_ws(ev.quote) in norm_ws(m.body_text) \
                and m.from_address == ev.from_
            check(ok, f"{rec.id} email evidence from {ev.from_}")

# ---- 3. planted data issues -----------------------------------------------
print("== planted data ==")


def rows(rel: str) -> list[dict]:
    with (HERE / "source-data" / rel).open(newline="") as f:
        return list(csv.DictReader(f))


orders = rows("pos/orders.csv")
lines = rows("pos/order_lines.csv")
customers = rows("pos/customers.csv")
products = rows("product_master/products.csv")
stores = rows("store_master/stores.csv")
snaps = rows("inventory/stock_daily.csv")
receipts = rows("inventory/stock_receipts.csv")

store_ids = {r["store_id"] for r in stores}
orphan_stores = {r["store_id"] for r in orders} - store_ids
check(orphan_stores == {"ST-0011"}, f"DQ-004 orphan store == ST-0011 (got {orphan_stores})")
check({r["store_id"] for r in snaps} - store_ids == {"ST-0011"},
      "DQ-004 ST-0011 also snapshots in inventory")

skus = [r["sku"] for r in products]
dupes = {s for s in skus if skus.count(s) > 1}
check(dupes == {"KW-1017", "KW-1042", "KW-1058"}, f"DQ-002 duplicate SKUs (got {sorted(dupes)})")

orphan_skus = {r["sku"] for r in lines} - set(skus)
check(orphan_skus == {"KW-0817", "KW-0823", "KW-0844"},
      f"DQ-003 orphan SKUs (got {sorted(orphan_skus)})")
for s in sorted(orphan_skus):
    n = sum(1 for r in lines if r["sku"] == s)
    check(n >= 2, f"DQ-003 {s} has >=2 orphan lines ({n})")

online = [o for o in orders if o["channel"] == "online"]
guest = [o for o in online if not o["customer_id"]]
rate = 100 * len(guest) / len(online)
check(35 <= rate <= 50, f"DQ-001 guest-checkout rate {rate:.0f}% (expect ~42%)")

loyal = sum(1 for c in customers if c["loyalty_id"])
check(20 <= 100 * loyal / len(customers) <= 30,
      f"DQ-007 loyalty populated {100*loyal/len(customers):.0f}% (expect ~25%)")

neg = [r for r in snaps if r["qty_on_hand"] and int(r["qty_on_hand"]) < 0]
check(len(neg) > 0 and {r["store_id"] for r in neg} == {"ST-0006"},
      f"DQ-005 negative qty only at ST-0006 ({len(neg)} rows)")

null = [r for r in snaps if r["qty_on_hand"] == ""]
check({(r["store_id"], r["snapshot_date"]) for r in null} == {("ST-0004", "2026-06-21")},
      f"DQ-006 null qty only ST-0004 on 2026-06-21 ({len(null)} rows)")

kw1042 = [r for r in snaps if r["sku"] == "KW-1042"]
zero_rate = 100 * sum(1 for r in kw1042 if r["qty_on_hand"] == "0") / len(kw1042)
check(zero_rate > 50, f"KW-1042 stockout rate {zero_rate:.0f}% (bestseller story)")

grain = {(r["snapshot_date"], r["store_id"], r["sku"]) for r in snaps}
check(len(grain) == len(snaps), "f_stock_snapshot grain unique (store×sku×day)")
check(len({r["order_line_id"] for r in lines}) == len(lines), "order_line_id unique")
check("WEB" in store_ids, "WEB virtual store present in store master")
croydon = [o for o in orders if o["store_id"] == "ST-0011"]
check(all(o["order_datetime"][:10] >= "2026-06-06" for o in croydon),
      f"ST-0011 trades only from 2026-06-06 ({len(croydon)} orders)")
returns = [r for r in lines if int(r["quantity"]) < 0]
check(len(returns) > 0, f"negative-qty return lines present ({len(returns)})")

# price change reflected in duplicated product rows
for sku, old_p, new_p in (("KW-1017", "29.99", "49.99"), ("KW-1042", "29.99", "34.99"),
                          ("KW-1058", "39.99", "49.99")):
    pair = {r["list_price"] for r in products if r["sku"] == sku}
    check(pair == {old_p, new_p}, f"{sku} price pair {old_p}->{new_p} (got {sorted(pair)})")

# ---- 4. cross-references ---------------------------------------------------
print("== cross-references ==")

uc_ids = {u.id for u in catalog.use_cases}
us_ids = {u.id for u in catalog.user_stories}
s_ids = {s.id for s in catalog.sources}
dq_ids = {d.id for d in catalog.data_quality_findings}
se_ids = {s.id for s in catalog.silver_entities}
m_ids = {m.id for f in catalog.facts for m in f.metrics}
dim_ids = {d.id for d in catalog.dimensions}
dim_names = {d.name for d in catalog.dimensions}
nfr_ids = {n.id for n in catalog.nfrs}
oq_ids = {o.id for o in catalog.open_questions}
dec_ids = {d.id for d in catalog.decision_log_index}
all_ids = uc_ids | us_ids | s_ids | dq_ids | se_ids | m_ids | dim_ids | nfr_ids | oq_ids | dec_ids

check(dec_ids == set(decisions), f"decision log index == ADR files ({sorted(dec_ids)})")
for u in catalog.user_stories:
    check(u.use_case in uc_ids, f"{u.id}.use_case {u.use_case} exists")
    for ref in u.linked_sources:
        check(ref in s_ids, f"{u.id} linked source {ref} exists")
    for ref in u.linked_metrics:
        check(ref in m_ids, f"{u.id} linked metric {ref} exists")
    for ref in u.linked_decisions:
        check(ref in dec_ids, f"{u.id} linked decision {ref} exists")
    if u.superseded_by:
        check(u.superseded_by in us_ids | dec_ids, f"{u.id} superseded_by {u.superseded_by} exists")
for d in catalog.data_quality_findings:
    check(d.source_id in s_ids, f"{d.id}.source_id exists")
    for ref in d.affects_user_stories:
        check(ref in us_ids, f"{d.id} affects {ref} exists")
for s in catalog.silver_entities:
    for ref in s.sources:
        check(ref in s_ids, f"{s.id} source {ref} exists")
for f in catalog.facts:
    for ref in f.source_silver_entities:
        check(ref in se_ids, f"{f.name} silver {ref} exists")
    for ref in f.conformed_dimensions:
        check(ref in dim_names, f"{f.name} dim {ref} exists")
for dim in catalog.dimensions:
    if dim.source_silver_entity:
        check(dim.source_silver_entity in se_ids, f"{dim.id} silver {dim.source_silver_entity} exists")
for dec in catalog.decision_log_index:
    for ref in dec.affects:
        check(ref in all_ids, f"{dec.id} affects {ref} exists")
for rec in decisions.values():
    for ref in rec.affects_requirements + rec.affects_sources:
        check(ref in all_ids, f"{rec.id} (ADR) affects {ref} exists")

# conformed-dimension contract
f_by_name = {f.name: f for f in catalog.facts}
shared = set(f_by_name["f_sales_line"].conformed_dimensions) & \
    set(f_by_name["f_stock_snapshot"].conformed_dimensions)
check({"d_store", "d_product", "d_date"} <= shared,
      f"facts share conformed dims {sorted(shared)}")

# ---- result ---------------------------------------------------------------
print()
if FAILURES:
    print(f"{len(FAILURES)} FAILURE(S)")
    sys.exit(1)
print("fixture consistent ✔")
