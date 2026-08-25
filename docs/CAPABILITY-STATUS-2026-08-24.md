# Platform capability status — 2026-08-24

This is an evidence-based view of the accelerator. “Implemented” is not enough:
**working** means exercised with representative inputs; **partial** means a
bounded slice works but the stage or hand-off is incomplete; **blocked** means
the next stage cannot safely consume the output.

## Executive view

| Area | State | What is genuinely working | What prevents production use |
|---|---|---|---|
| Discovery | Partial, structurally complete | Multi-format intake, normalization, citations, all 7 expected silver entities, 5 dimensions, 2 canonical facts and guarded non-destructive consolidation | Source/fact/metric aliases still overproduce the catalogue; use cases/stories remain above the approved shape |
| Modelling | Partial | Isolated golden path profiles sources, detects planted DQ issues, builds a logical model and emits gold mappings | The newly repaired Discovery hand-off still needs a fresh chained proof; silver mapping remains partly hand-authored |
| Build | Partial, strongest stage | Existing-YAML routing, upload, Fabric execution, observation, SQL verification, runtime binding and safe full-load replacement are live-proven | Current full 15-table run has not passed; generated-YAML path is proven only for the first mapping slice/table |
| Cross-suite orchestration | Partial | Explicit guards stop invalid hand-offs; fail-fast evidence, suppressed external writes and bounded retries work | No durable queue/checkpoint store, incomplete engagement manifest/preflight, no successful discovery → modelling → build run |
| Microsoft Agent Framework | Opt-in, execution proven; semantics gated | MappingParser → ConfigGenerator → PipelineValidator, artifact hand-off, deterministic lint and bounded debug retry | Live `d_store` output diverged from the accepted mapping (merge/key/sentinel changes); checkpoints are in-memory only |

## Discovery

### Working

- Transcript, email and questionnaire normalization.
- Artifact-by-artifact extraction with source citations.
- Code-enforced guards: no uncited requirement, no unsupported approval, no
  silent contradiction resolution.
- Failure visibility: an unusable catalogue is stopped before modelling rather
  than silently producing invented mappings.
- Kingsway live intake reached all seven supplied artifacts and extracted 148
  candidate items.

### Not yet working end to end

- Guarded consolidation now supersedes rather than deletes and reduced the
  latest full run to 7 active use cases and 15 active stories. This is safer
  and materially closer, but still above the approved 2 / 9 catalogue.
- The original run left every structural section empty (0/33). Typed evidence
  convergence now produces every structural family and scores 25 matched / 8
  missing under the corrected content-based evaluator on the latest
  seven-artifact Opus rerun, with all 6/6 behavioural traps passing. All 7
  expected silver entities, all 5 dimensions and both canonical facts are
  present. Semantic aliases still overproduce sources/facts/metrics.
- Re-ingestion is not sufficiently idempotent or evidence-preserving at the
  catalogue level.

### Handoff decision

Discovery → Modelling is now **eligible for a bounded chained validation**:
the structural starvation condition has been removed, but the output is not
approved for autonomous build planning until alias noise and the remaining
semantic gaps are resolved.

The bounded full-4 probe mapped and profiled POS, product master and inventory,
finding all 7/7 planted DQ issues, but exposed a missing `store_master` source.
The source-manifest coverage check now blocks before modelling instead of
continuing with an incomplete profile set.

Full-5 clears that source-manifest gate: POS, product master, store master and
inventory all profile successfully; the chained deterministic run finds 7/7
planted DQ issues and renders 14 mappings. Discovery scores 29 matched / 4
missing / 14 extra before the latest lineage recovery, with all eight canonical
metrics attached and matched. Four mapping keys remain unresolved, so this is
a successful deterministic hand-off proof rather than approval for autonomous
build. The subsequent bounded Opus overlay resolved all four to columns that
exist in the profiled schemas, leaving zero unresolved keys and zero unsupported
stages across 14 mappings. Executable-semantic comparison remains the next gate.

Full-6 now produces the exact 14-entity mapping shape (7 silver, 5 dimensions,
2 facts), with 7/7 DQ issues, zero unresolved joins and zero unsupported stages.
Discovery itself scores 31 matched / 2 missing / 12 extra with all 6/6 traps.
The remaining pre-Build mismatch is routing vocabulary: generated source-name
slugs differ from the current engagement's explicit source-system directories.
Routing must come from the engagement contract, not name inference.

That routing gate is now implemented and replay-proven. Catalogue sources carry
a validated `source_system`; the Kingsway manifest binds all four exact values,
and full-6 regenerates `pos`, `product_master`, `store_master` and `inventory`
paths. The remaining scope discrepancy is the hand-authored `category` silver
table, which is not present in the approved Discovery catalogue.

The first executable-semantic comparison caught `f_sales_line` being
misclassified as a periodic snapshot and an inferred `line_no` natural key that
does not exist in the profiled schema. Transaction classification is corrected;
natural keys are now included in the hard schema gate. Full-6 reports one
unresolved natural key plus two resolvable date joins instead of a false zero.

The schema-constrained Opus overlay subsequently resolved three natural keys
(`order_line_id`, `customer_id`, receipt identifier) and both date joins. All
selections were restricted to profiled unique/non-null columns. The 14-mapping
result now reports 14 verified keys, zero unresolved and zero unsupported
stages; missing keys are explicitly gated even when no dedupe stage exists.

## Modelling

### Working

- Deterministic source profiling and read-only connector contract.
- Isolated Kingsway golden run found all 7/7 planted DQ issues.
- The golden run produced 14 mapping files and resolved 8 keys with no
  unresolved keys.
- SourceProfiler → Modeller → SourceToTargetMapper artifact hand-offs work in
  isolated tests and golden-fixture execution.

### Partial or missing

- The live chained run correctly failed because discovery supplied no usable
  sources; therefore modelling has not been proven against genuine discovery
  output.
- Gold dimension/fact mapping is implemented; silver conformance mapping is not
  a complete generated contract, so Kingsway silver YAML remains hand-authored.
- Source-system routing slugs are inferred rather than carried explicitly from
  the catalogue.

### Handoff decision

Modelling → Build is **working for approved/golden gold mappings** and **manual
silver YAML**, but not yet for an autonomous discovery-derived engagement.

## Build

### Live-proven

- `--from-yaml` validation, deterministic silver routing and Fabric upload.
- Explicit lakehouse and published-environment notebook bindings.
- Per-table template execution, observation and SQL endpoint row verification.
- `--no-external-writes` suppresses ADO comments, work items, PRs and state
  changes while preserving Fabric verification.
- Unique run evidence and fail-fast table sweep behaviour.
- Atomic full-load preservation: `pos_order` rebuilt to 291 rows; an intentional
  transformation failure left the prior 291-row table queryable; a final valid
  rebuild again returned 291.
- Delivery Partner Azure-hosted `claude-opus-4-7` mapping slice with live Fabric validation;
  execution succeeded, but the generated semantics remain gated.

### Not yet proven

- A clean 15-table Kingsway build with the current fixes.
- Full generated mapping → YAML → build semantics for every gold shape.
- Commit-interruption behaviour during the Delta transaction itself.
- Reliable Observer load/run correlation; empty run metrics still occur.

## Orchestration and decisions

| Decision or hand-off | Current behaviour | Assessment |
|---|---|---|
| Invalid discovery catalogue → modelling | Starvation guard stops the chain and names the upstream stage | Correct |
| Mapping/YAML/validation failure | Bounded debug loop, maximum four attempts | Correct, now retained by the Agent Framework opt-in path |
| Deterministic expression error | Code linter blocks Fabric execution | Correct |
| Missing gold dependency | Fails before workspace execution | Correct for safety; automatic dependency planning remains future work |
| Fabric transient failure | Classified and retried within a bound | Correct in tests; broader live fault injection remains |
| Fabric deterministic failure | Stops without wasteful retry | Live-proven with missing-column failure |
| Failed full-load transformation | Previous Delta table remains queryable | Live-proven |
| Verification mode escalation | External ADO writes are suppressed and listed | Correct |
| Long-running webhook | Request remains synchronous | Incorrect for Container Apps; needs queue + worker/job |
| Checkpoint recovery | Agent Framework file checkpoints persist across process/storage instances; live resume skipped completed parser work and retained semantic safety | Suitable for a single worker or mounted volume; multi-replica Azure coordination still needs Blob/Cosmos/SQL-backed storage and leases |
| Release selection | Fixes can live on different branches | Unsafe until a release manifest/required-fix gate is enforced |
| Gold table without reconciliation spec | Records an optional skip instead of converting a verified build into failure | Corrected after the live `d_store` run exposed the mismatch |

## Microsoft Agent Framework adoption boundary

The opt-in switch is `--agent-framework-mapping-slice`. It replaces only the
three fuzzy mapping steps and retains the established deterministic gates and
side-effect workflow. The initial Kingsway `d_store` structural comparison scored:

- Classic path: 7/8 golden requirements (87.5%); omitted `check_dups`.
- Agent Framework path: 8/8 (100%); also emitted sentinel handling.

The subsequent live build proved this score was too permissive: the candidate
also changed overwrite to merge and key generation, and added a row (12 versus
the accepted 11). The switch remains diagnostic only. Do not remove the classic
path until the executable contract matches an approved mapping and the framework
path proves durable checkpoint resume. Do not migrate deterministic routing,
dependency checks, SQL verification or safety guards into LLM decision-making.

The accepted YAML was subsequently restored through the no-external-writes
workflow and `dimension.d_store` returned to 11 rows.

The deterministic semantic gate was then added and live-proven. A fresh Opus
candidate proposed merge strategy, source-alias, default, key-expression and
extra-stage changes. The workflow stopped at `approved_executable_semantics` in
13 ms, before dependency resolution, workspace lease, YAML routing/upload or
notebook execution. The approved Fabric table remained at 11 rows.

## Framework version

The environment and optional dependency both use
`agent-framework-core==1.15.0`. On 2026-08-24 the Python package index reported
1.15.0 as the latest stable release. The repository deliberately pins the core
package rather than the umbrella package, which installs every provider and
previously introduced an unrelated dependency conflict.

Durable resume is now proven with the framework's native
`FileCheckpointStorage`. A live Delivery Partner Opus run persisted four checkpoints. A new
run resumed from the post-parser checkpoint in 43 seconds without repeating
MappingParser, reattached restored artifacts to the outer workflow, and reached
the semantic gate. The approved Fabric table remained at 11 rows. This proves
process-level resume, not distributed exactly-once execution across replicas.

## Next proof sequence

1. Make generated executable semantics match the approved mapping contract;
   the opt-in `d_store` workflow executed but failed this quality gate.
2. Replace the proven file-backed checkpoint adapter with a distributed Azure
   implementation and idempotent worker lease for multi-replica Container Apps.
3. Run the repaired Discovery → Modelling hand-off and score it against the
   planted DQ and mapping golden before widening autonomy.
4. Generate or formally approve silver mappings rather than relying on
   hand-authored YAML.
5. Run the clean 15-table Kingsway build, then package the API/worker for Azure
   Container Apps.
