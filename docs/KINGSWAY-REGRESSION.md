# Kingsway regression suite — re-running the full-pipeline trial

The 2026-07-12 live trial (EVALUATION.md + FINDINGS-BACKLOG.md in
`runs/kingsway-2026-07-12-full-e2e/`) is repeatable. Re-run it after each fix
batch and compare scores; the findings epics in ADO are
**58336** (agents) and **58337** (engine), findings tagged
`kingsway-e2e-findings`.

## Prereqs (once per machine/session)

```bash
az login                       # Entra; everything authenticates from this
cd fabric-data-platform-agents # worktree of the branch under test
python3 -m venv .venv && .venv/bin/pip install -e '.[dev]' python-dotenv
# .env: LLM_BACKEND=azure_openai, AZURE_OPENAI_ENDPOINT/API_KEY/DEPLOYMENT
#       (key: az cognitiveservices account keys list -n ai-colleagues -g tech-n-data-agents)
#       AZURE_DEVOPS_ORG_URL=https://dev.azure.com/KPMG-UK, AZURE_DEVOPS_PROJECT=tech-n-data
# NB finding C1: pin agent models in config/settings.yaml or the run silently uses gpt-4o.
```

## Stage runs (each writes a scored report; publish via web/)

| Stage | Command | Watch for |
|---|---|---|
| Discovery | `python scripts/run_kingsway_discovery_e2e.py --out runs/<id>` | golden match % (A1/A2: was 0/33), traps 6/6, consolidation counts (golden 2 UC / 9 US) |
| Modelling (isolated) | `python scripts/run_kingsway_modelling_e2e.py --out runs/<id>/modelling-golden` | planted DQ n/7 (was 2/7; B1/B2 target ≥6), keys 10/10, 14 mapping files |
| Modelling (chained) | same with `--catalog <discovery output>` | must NOT be silently empty (A3) |
| Planning | `dp-plan propose examples/engagements/kingsway/expected/requirements-catalog.yaml` then `apply --yes` | no duplicate conformed-dim tasks (B4) |
| Fabric stack | `python scripts/provision_kingsway_stack.py` (idempotent-ish; `--skip-envs` on re-run) | one-time per stack; reuses existing Kingsway-Retail-* workspaces |
| Build | `python scripts/run_kingsway_build_e2e.py` (`--only`, `--tables` to scope) | 15/15 count-verified; how many gold tables survive the FULL LLM path (was 3/7 — A4/A4b/B3/B6 progress metric) |

Publish any run: copy its `run-report.json` to `web/data/runs/<id>/report.json`,
`python web/build.py`, serve `web/` on :8742.

## Ground truth (what "right" looks like)

- Silver: pos_order 291 · pos_order_line 645 · customer 120 · **product 60**
  (63 source rows − 3 planted dup SKUs) · category 10 · store 11 ·
  stock_snapshot 2772 · stock_receipt 202
- Gold: d_store 11 · d_product 60 · d_customer 120 · d_channel 2 ·
  d_date 1096 · f_sales_line **645** (fan-out here = duplicate NKs upstream) ·
  f_stock_snapshot 2772
- Planted DQ ground truth: `examples/engagements/kingsway/source-data/planted-dq-issues.md`

## The regression question per finding

Fix batches should flip specific scores: A1 → structural golden match > 0;
A2 → UC count converges toward 2; A4 → silver tables build WITHOUT
`design/yaml-authored/` fallbacks; B3/D7 → product dedupe works via the
design's own stage; B6 → d_store has attributes; B7 → dims carry UNKNOWN
members and fact FK sentinel-rate becomes measurable; D6 → a failed rebuild
leaves the previous table intact.

## Test artifacts / cleanup

Everything is disposable and tagged: Fabric workspaces `Kingsway-Retail-*`
(capacity d3fd30ac), ADO work items tagged `kingsway-e2e-test` (backlog) and
`kingsway-e2e-findings` (findings), PR 26679 + branch
`agents/f_stock_snapshot-58275`, demos branch `test/kingsway-retail-e2e`.
The engagement scaffold (retail/) doubles as the second sector accelerator
skeleton if ever promoted.
