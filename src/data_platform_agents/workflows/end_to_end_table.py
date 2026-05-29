"""End-to-end table workflow.

Drives a ticket from creation to a merged PR via the state machine in
docs/PRODUCTIONIZATION_PLAN.md:

    parse_mapping -> generate_yaml -> validate_schema -> ensure_workspace
      -> upload_yaml -> run_silver -> run_gold -> observe -> reconcile
      -> open_pr -> done

Transitions:
  - parse_mapping / generate_yaml / validate_schema failures -> debug_engineer,
    bounded retry (max_debug_iterations).
  - run_silver / run_gold failures -> debug_engineer with observer report,
    same bounded retry.
  - reconcile failure -> debug_engineer (treat as a data bug), retry from
    generate_yaml.
  - Any state exhausted past max_debug_iterations -> escalate (ADO comment +
    Teams notification + open agent-failure bug). The escalation channels
    themselves are wired by the ADOIntegrator.

State transition / retry / timeout policy is intentionally explicit here
rather than in YAML for the first cut; once it stabilises move it to
config/workflow.yaml.
"""

from __future__ import annotations

from datetime import datetime, timezone
from typing import TYPE_CHECKING, Any

from ..agents import (
    ADOIntegrator,
    ConfigGenerator,
    DebugEngineer,
    Executor,
    FabricUploader,
    MappingParser,
    Observer,
    PipelineValidator,
    Reconciler,
    WorkspacePoolManager,
)
from ..core.base_agent import AgentContext
from .base import BaseWorkflow, WorkflowResult, WorkflowStatus

if TYPE_CHECKING:
    from ..core.runtime import AgentRuntime


class EndToEndTableWorkflow(BaseWorkflow):
    """One-shot ticket-to-PR workflow for new-table or table-change requests."""

    name = "EndToEndTableWorkflow"
    description = (
        "Drives a ticket from mapping file through Fabric execution, "
        "reconciliation, and PR merge."
    )
    max_debug_iterations: int = 3

    async def execute(
        self,
        request: str,
        ticket_id: str | None = None,
        **kwargs: Any,
    ) -> WorkflowResult:
        """Run the full state machine.

        Required kwargs:
          - repo_path:    absolute path to the data-platform repo on disk
          - table_name:   target table (e.g. "d_contact")
          - layer:        "silver" or "gold" -- which orchestrator to run
        Optional:
          - run_files:    list of YAML filenames the orchestrator should scope to
        """
        result = self._create_result("end_to_end_table")
        result.status = WorkflowStatus.RUNNING

        repo_path = kwargs["repo_path"]
        table_name = kwargs["table_name"]
        layer = kwargs["layer"]

        # Verification kwargs (ADO #56364 — support running from an existing
        # YAML and skip the PR step). When ``from_yaml`` is given, the workflow
        # bypasses MappingParser+ConfigGenerator+PipelineValidator+lint and
        # uses the file's contents as ``yaml_config`` directly. When
        # ``skip_pr`` is true, ADOIntegrator is skipped at the end.
        from_yaml = kwargs.get("from_yaml")
        skip_pr = bool(kwargs.get("skip_pr"))

        # Scope the orchestrator run to just this ticket's table by default, so
        # one ticket builds one table (not the whole layer). An explicit
        # run_files kwarg overrides. The Executor passes this to the notebook,
        # which scopes resolve_yaml_paths to the named file.
        run_files = kwargs.get("run_files") or [f"{table_name}.yaml"]

        context = AgentContext(
            workflow_id=result.workflow_id,
            ticket_id=ticket_id,
            artifacts={
                "repo_path": repo_path,
                "table_name": table_name,
                "layer": layer,
                "run_files": run_files,
            },
        )

        # Seed yaml_config from disk and skip the LLM YAML pipeline.
        if from_yaml:
            from pathlib import Path as _P
            yaml_path = _P(from_yaml)
            if not yaml_path.is_file():
                result.error = f"from_yaml file not found: {yaml_path}"
                result.status = WorkflowStatus.FAILED
                return result
            context.artifacts["yaml_config"] = yaml_path.read_text()
            self.log.info("from_yaml_seeded", path=str(yaml_path))

        agents = {
            "MappingParser": MappingParser(self.runtime),
            "ConfigGenerator": ConfigGenerator(self.runtime),
            "PipelineValidator": PipelineValidator(self.runtime),
            "DebugEngineer": DebugEngineer(self.runtime),
            "WorkspacePoolManager": WorkspacePoolManager(self.runtime),
            "FabricUploader": FabricUploader(self.runtime),
            "Executor": Executor(self.runtime),
            "Observer": Observer(self.runtime),
            "Reconciler": Reconciler(self.runtime),
            "ADOIntegrator": ADOIntegrator(self.runtime),
        }

        # ---- 1. parse_mapping (skipped when from_yaml is set) ----
        if not from_yaml:
            if not await self._run_step(result, context, agents["MappingParser"],
                                        "parse_mapping",
                                        task=f"Parse the mapping file for {table_name} linked to ticket {ticket_id}"):
                return self._escalate(result, context, agents, "parse_mapping_failed")

        # ---- 2. generate_yaml + 3. validate_schema (with debug loop) ----
        # The LLM validator can give false passes (it may paraphrase expressions
        # into working SQL). So after it passes we ALSO run a deterministic
        # expression linter that resolves every expression's column refs against
        # the real source schema — catching e.g. hash(TargetAlias) which the
        # engine cannot resolve. A lint failure is treated like a validation
        # failure and fed back to the DebugEngineer.
        if not from_yaml:
            for attempt in range(self.max_debug_iterations + 1):
                if await self._run_step(result, context, agents["ConfigGenerator"],
                                        f"generate_yaml_attempt_{attempt + 1}",
                                        task="Generate the delta-gen YAML config from the parsed mapping spec"):
                    if await self._run_step(result, context, agents["PipelineValidator"],
                                            f"validate_schema_attempt_{attempt + 1}",
                                            task="Validate the generated YAML config against the delta-gen schema"):
                        lint_problems = await self._lint_expressions(context)
                        step = self._add_step(result, f"lint_expressions_attempt_{attempt + 1}", "ExprLint")
                        self._complete_step(
                            step,
                            type("R", (), {"success": not lint_problems, "status": None,
                                           "error": None if not lint_problems else "; ".join(lint_problems),
                                           "output": lint_problems, "artifacts": {}})(),
                        )
                        if not lint_problems:
                            break
                        # feed the deterministic errors to the debugger
                        context.artifacts["validation_errors"] = lint_problems
                        self.log.warning("expr_lint_failed", problems=lint_problems)
                if attempt < self.max_debug_iterations:
                    await self._run_step(result, context, agents["DebugEngineer"],
                                         f"debug_yaml_attempt_{attempt + 1}",
                                         task="Identify the YAML generation or validation error and propose a fix")
            else:
                return self._escalate(result, context, agents, "yaml_validation_failed")

        # ---- 3b. dependency gate: a table that joins to other gold tables
        # (e.g. a fact referencing dimensions) needs those built FIRST. Verify
        # every gold dependency exists before building the target; fail fast
        # with an actionable message if any are missing. (Auto-building the
        # missing chain is a follow-up; verifying unblocks facts whose dims
        # already exist — the common case.)
        deps_ok, deps_detail = await self._resolve_dependencies(context)
        step = self._add_step(result, "resolve_dependencies", "FabricClient")
        self._complete_step(
            step,
            type("R", (), {"success": deps_ok, "status": None,
                           "error": None if deps_ok else deps_detail,
                           "output": deps_detail, "artifacts": {}})(),
        )
        context.artifacts["dependency_check"] = deps_detail
        if not deps_ok:
            self.log.warning("missing_dependencies", detail=deps_detail)
            return self._escalate(result, context, agents, f"missing_dependencies: {deps_detail}")

        # ---- 4. ensure_workspace (lease a pool) ----
        if not await self._run_step(result, context, agents["WorkspacePoolManager"],
                                    "lease_pool", task="lease"):
            return self._escalate(result, context, agents, "no_pool_available")

        try:
            # ---- 4b. route YAML to the right local + remote path -----------------
            # Silver YAMLs live under datalake/inputs/silver/{source_system}/{name}.yaml;
            # gold under datalake/inputs/gold/{dimension|fact}/{name}.yaml. Done in
            # code (not in the LLM) so the routing rule is auditable and uniform.
            route_ok, route_detail = self._route_yaml_for_upload(context)
            step = self._add_step(result, "route_yaml", "SilverRouter")
            self._complete_step(
                step,
                type("R", (), {"success": route_ok, "status": None,
                               "error": None if route_ok else route_detail,
                               "output": route_detail, "artifacts": {}})(),
            )
            if not route_ok:
                return self._escalate(result, context, agents, f"yaml_routing_failed: {route_detail}")

            # ---- 5. upload_yaml ----
            if not await self._run_step(result, context, agents["FabricUploader"],
                                        "upload_yaml",
                                        task="Upload generated YAMLs to the leased pool's lakehouse Files/"):
                return self._escalate(result, context, agents, "upload_failed")

            # ---- 6. run_silver / 7. run_gold + observe + debug loop ----
            for attempt in range(self.max_debug_iterations + 1):
                if not await self._run_step(result, context, agents["Executor"],
                                            f"run_{layer}_attempt_{attempt + 1}",
                                            task=f"Run the {layer}-orchestrator notebook"):
                    await self._run_step(result, context, agents["Observer"],
                                         f"observe_{layer}_attempt_{attempt + 1}",
                                         task="Read the failed run's metrics and DQ violations")
                    if attempt < self.max_debug_iterations:
                        await self._run_step(result, context, agents["DebugEngineer"],
                                             f"debug_run_attempt_{attempt + 1}",
                                             task="Interpret the observation report and propose a YAML or notebook fix")
                        continue
                    return self._escalate(result, context, agents, f"{layer}_run_failed")

                # Run succeeded -- observe it
                if not await self._run_step(result, context, agents["Observer"],
                                            f"observe_{layer}_attempt_{attempt + 1}",
                                            task="Read the run metrics and DQ violations for the successful run"):
                    return self._escalate(result, context, agents, "observation_failed")
                obs = context.artifacts.get("observation_report") or {}
                if obs.get("verdict") in ("pass", "pass_no_metrics"):
                    break
                if attempt < self.max_debug_iterations:
                    await self._run_step(result, context, agents["DebugEngineer"],
                                         f"debug_dq_attempt_{attempt + 1}",
                                         task="Interpret DQ violations and propose a YAML fix")
                    continue
                return self._escalate(result, context, agents, "dq_threshold_exceeded")

            # ---- 7b. existence gate: the orchestrator "completing" does NOT mean
            # our table was built. Confirm the target table exists and has rows
            # before we claim success. This catches false successes where the
            # notebook ran the existing layer but never picked up the new YAML.
            built_ok, built_detail = await self._assert_table_built(
                table_name, schema=self._target_schema(context)
            )
            step = self._add_step(result, "verify_table_built", "FabricClient")
            self._complete_step(
                step,
                type("R", (), {"success": built_ok, "status": None,
                               "error": None if built_ok else built_detail,
                               "output": built_detail, "artifacts": {}})(),
            )
            context.artifacts["table_build_check"] = built_detail
            if not built_ok:
                self.log.error("table_not_built", detail=built_detail)
                return self._escalate(result, context, agents, f"table_not_built: {built_detail}")

            # ---- 8. reconcile (gold only -- silver runs don't reconcile against a business spec) ----
            if layer == "gold":
                if not await self._run_step(result, context, agents["Reconciler"],
                                            "reconcile",
                                            task="Run the reconciliation spec against the gold table"):
                    return self._escalate(result, context, agents, "reconcile_failed")

            # ---- 9. open_pr (auto-merge to main per locked policy) ----
            if skip_pr:
                step = self._add_step(result, "open_pr_skipped", "ADOIntegrator")
                self._complete_step(
                    step,
                    type("R", (), {"success": True, "status": None,
                                   "error": None,
                                   "output": "skip_pr=true (verification mode)",
                                   "artifacts": {}})(),
                )
                self.log.info("open_pr_skipped", reason="skip_pr_flag")
            else:
                if not await self._run_step(result, context, agents["ADOIntegrator"],
                                            "open_pr",
                                            task="Commit YAMLs to a feature branch, open PR to main with auto-complete enabled, link to ticket"):
                    return self._escalate(result, context, agents, "pr_open_failed")

        finally:
            # Always release the pool, even on failure
            await self._run_step(result, context, agents["WorkspacePoolManager"],
                                 "release_pool", task="release")

        return self._finalize_result(result, success=True)

    # =========================================================================
    # Internals
    # =========================================================================

    async def _resolve_dependencies(self, context: AgentContext) -> tuple[bool, str]:
        """Verify every gold dependency of the target table exists.

        Gold dependencies are the YAML `sources` whose schema is a gold output
        schema (dimension/fact) — e.g. a fact's join sources to d_adviser,
        d_date. The primary silver source (schema silver_*) is upstream and
        assumed present. Returns (ok, human-readable detail).
        """
        yaml_config = context.artifacts.get("yaml_config")
        if not yaml_config:
            return True, "no yaml to resolve"
        try:
            import yaml as _yaml

            from ..tools.fabric_tools import FabricClient

            doc = _yaml.safe_load(yaml_config) or {}
            deps: list[tuple[str, str]] = []
            for src in doc.get("sources", []) or []:
                schema = (src.get("schema") or "").lower()
                table = src.get("table")
                if table and schema in ("dimension", "fact"):
                    deps.append((schema, table))
            if not deps:
                return True, "no gold dependencies"

            client = FabricClient()
            missing = []
            present = []
            for schema, table in deps:
                try:
                    exists = await client.validate_table_exists(table, schema_name=schema)
                except Exception as e:
                    exists = False
                    self.log.warning("dep_check_error", dep=f"{schema}.{table}", error=str(e))
                (present if exists else missing).append(f"{schema}.{table}")
            if missing:
                return False, (
                    f"missing upstream gold tables: {missing}. Build these first "
                    f"(present: {present or 'none'})"
                )
            return True, f"all {len(present)} gold dependencies present: {present}"
        except Exception as e:
            self.log.warning("resolve_dependencies_error", error=str(e))
            return True, f"dependency check skipped (error: {e})"

    async def _lint_expressions(self, context: AgentContext) -> list[str]:
        """Deterministically check the generated YAML's expressions against the
        real source schema. Returns a list of problems (empty = clean)."""
        yaml_config = context.artifacts.get("yaml_config")
        if not yaml_config:
            return []
        try:
            import yaml as _yaml

            from ..tools.expr_lint import lint_yaml_expressions
            from ..tools.fabric_tools import execute_sql_query

            doc = _yaml.safe_load(yaml_config) or {}
            sources = doc.get("sources") or []
            if not sources:
                return []
            src = sources[0]
            schema = src.get("schema")
            table = src.get("table")
            alias = src.get("name", "src")
            if not schema or not table:
                return []
            r = await execute_sql_query.func(
                sql=(
                    "SELECT COLUMN_NAME FROM INFORMATION_SCHEMA.COLUMNS "
                    f"WHERE TABLE_SCHEMA = '{schema}' AND TABLE_NAME = '{table}'"
                )
            )
            if r.get("error") or not r.get("rows"):
                # can't resolve source columns -> skip (don't false-fail)
                return []
            source_columns = [row[0] for row in r["rows"]]
            return lint_yaml_expressions(yaml_config, source_columns, source_alias=alias)
        except Exception as e:
            self.log.warning("expr_lint_error", error=str(e))
            return []

    def _target_schema(self, context: AgentContext) -> str:
        """Derive the target schema (dimension/fact) from the generated YAML,
        falling back to the table-name prefix (f_ -> fact, else dimension)."""
        yaml_config = context.artifacts.get("yaml_config", "") or ""
        for line in yaml_config.splitlines():
            if line.strip().startswith("target_schema:"):
                val = line.split(":", 1)[1].strip().strip("\"'")
                if val:
                    return val
        table_name = context.artifacts.get("table_name", "") or ""
        return "fact" if table_name.startswith("f_") else "dimension"

    def _route_yaml_for_upload(self, context: AgentContext) -> tuple[bool, str]:
        """Write the generated YAML to its layered local path and populate
        ``yaml_uploads`` with the matching Files/-relative remote path.

        Silver routing (the focus of ADO #56292) uses ``extensions.source_system``
        validated against the allowed set in ``silver_routing``. Gold falls back
        to ``target_schema`` (dimension/fact). Returns ``(ok, detail)``.
        """
        import yaml as _yaml

        from ..tools.silver_routing import (
            InvalidSourceSystemError,
            compute_silver_local_path,
            compute_silver_remote_path,
        )

        yaml_config = context.artifacts.get("yaml_config")
        if not yaml_config or not isinstance(yaml_config, str):
            return False, "missing yaml_config artifact"

        try:
            parsed = _yaml.safe_load(yaml_config) or {}
        except _yaml.YAMLError as e:
            return False, f"yaml_config is not valid YAML: {e}"

        if not isinstance(parsed, dict):
            return False, "yaml_config did not parse to a mapping"

        name = parsed.get("name") or context.artifacts.get("table_name")
        layer = parsed.get("layer") or context.artifacts.get("layer")
        if not name or not layer:
            return False, f"yaml_config missing name/layer (name={name!r}, layer={layer!r})"

        repo_path = context.artifacts.get("repo_path")
        if not repo_path:
            return False, "repo_path artifact is required to route YAML"

        if layer == "silver":
            ext = parsed.get("extensions") or {}
            source_system = ext.get("source_system")
            try:
                local_path = compute_silver_local_path(repo_path, name, source_system)
                remote_path = compute_silver_remote_path(name, source_system)
            except (InvalidSourceSystemError, ValueError) as e:
                return False, f"silver routing failed: {e}"
        elif layer == "gold":
            target_schema = parsed.get("target_schema") or self._target_schema(context)
            if target_schema not in ("dimension", "fact"):
                return False, f"gold target_schema must be dimension|fact (got {target_schema!r})"
            from pathlib import Path
            local_path = Path(repo_path) / "datalake/inputs/gold" / target_schema / f"{name}.yaml"
            remote_path = f"inputs/gold/{target_schema}/{name}.yaml"
        else:
            return False, f"unsupported layer for routing: {layer!r}"

        local_path.parent.mkdir(parents=True, exist_ok=True)
        local_path.write_text(yaml_config)

        context.artifacts["yaml_uploads"] = [
            {
                "local_path": str(local_path),
                "layer": layer,
                "remote_path": remote_path,
            }
        ]
        return True, f"routed {layer} YAML to {remote_path}"

    async def _assert_table_built(self, table_name: str, schema: str = "dimension") -> tuple[bool, str]:
        """Confirm the target table exists in OneLake AND has rows.

        Returns (ok, detail). The SQL endpoint metadata can lag the lakehouse,
        so existence is checked against OneLake DFS (ground truth); the row
        count is best-effort via the SQL endpoint.
        """
        from ..tools.fabric_tools import FabricClient, execute_sql_query

        client = FabricClient()
        try:
            exists = await client.validate_table_exists(table_name, schema_name=schema)
        except Exception as e:
            return False, f"existence check error: {e}"
        if not exists:
            return False, f"{schema}.{table_name} does not exist in the lakehouse after run"

        # Best-effort row count (endpoint may lag; don't fail solely on a count error).
        try:
            r = await execute_sql_query.func(sql=f"SELECT COUNT(*) AS n FROM {schema}.{table_name}")
            if not r.get("error") and r.get("rows"):
                n = r["rows"][0][0]
                if isinstance(n, int) and n <= 0:
                    return False, f"{schema}.{table_name} exists but is empty (0 rows)"
                return True, f"{schema}.{table_name} exists with {n} rows"
        except Exception:
            pass
        return True, f"{schema}.{table_name} exists (row count unavailable — endpoint may be syncing)"

    async def _run_step(self, result, context, agent, step_name: str, task: str) -> bool:
        """Run one agent step and record its outcome. Returns True on success."""
        step = self._add_step(result, step_name, agent.name)
        try:
            agent_result = await agent.execute(task=task, context=context)
        except Exception as e:
            agent_result = type(
                "Err", (),
                {"success": False, "status": None, "error": str(e), "output": None, "artifacts": {}},
            )()
        self._complete_step(step, agent_result)
        if getattr(agent_result, "artifacts", None):
            # Merge artifacts back into the context so downstream agents can read them
            for k, v in agent_result.artifacts.items():
                context.artifacts[k] = v
                result.artifacts[k] = v
        return bool(getattr(agent_result, "success", False))

    def _escalate(self, result, context, agents, reason: str) -> WorkflowResult:
        """Run the three-channel escalation when the workflow gives up."""
        self.log.warning("workflow_escalation", reason=reason, ticket=context.ticket_id)
        # Fire-and-forget escalation (ADO comment, Teams, agent-failure bug).
        # ADOIntegrator does the real work; failures here don't block the
        # workflow's failed status.
        try:
            import asyncio
            asyncio.get_event_loop().create_task(
                agents["ADOIntegrator"].execute(
                    task=f"Escalate workflow failure: {reason}", context=context
                )
            )
        except Exception:
            pass
        return self._finalize_result(result, success=False, error=reason)
