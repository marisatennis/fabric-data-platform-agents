"""Microsoft Agent Framework migration seam.

This module deliberately wraps the existing domain agents instead of rewriting
them.  It lets us prove Agent Framework execution, events, and checkpointing on
one vertical slice while the established workflow remains the production path.
"""

from __future__ import annotations

from copy import deepcopy
from dataclasses import dataclass, field
import hashlib
import json
from typing import TYPE_CHECKING, Any

from agent_framework import Executor, InMemoryCheckpointStorage, WorkflowBuilder, handler
from agent_framework import WorkflowContext as FrameworkContext

from .base_agent import AgentContext, AgentResult

if TYPE_CHECKING:
    from .base_agent import BaseAgent
    from .runtime import AgentRuntime


class AgentFrameworkStepError(RuntimeError):
    """A wrapped domain agent failed and the workflow must stop."""


@dataclass
class AgentFrameworkState:
    """Typed state passed between framework executors."""

    context: AgentContext
    completed_steps: list[str] = field(default_factory=list)
    results: dict[str, AgentResult] = field(default_factory=dict)


class DomainAgentExecutor(Executor):
    """Adapt an existing ``BaseAgent`` to an Agent Framework executor."""

    def __init__(self, *, id: str, agent: BaseAgent, task: str, final: bool = False) -> None:
        super().__init__(id=id)
        self.agent = agent
        self.task = task
        self.final = final

    @handler
    async def handle(
        self,
        state: AgentFrameworkState,
        ctx: FrameworkContext[AgentFrameworkState, AgentFrameworkState],
    ) -> None:
        result = await self.agent.execute(task=self.task, context=state.context)
        state.results[self.id] = result
        if not result.success:
            raise AgentFrameworkStepError(
                f"{self.id} failed: {result.error or 'no error detail'}"
            )
        # Match EndToEndTableWorkflow._run_step: downstream agents consume the
        # artifacts emitted by the previous domain agent through AgentContext.
        state.context.artifacts.update(result.artifacts)
        state.completed_steps.append(self.id)
        if self.final:
            await ctx.yield_output(state)
        else:
            await ctx.send_message(state)


def build_mapping_validation_workflow(
    runtime: AgentRuntime,
    *,
    checkpoint_storage: Any | None = None,
):
    """Build the first migration slice: mapping -> YAML -> validation."""
    from ..build.agents import ConfigGenerator, MappingParser, PipelineValidator

    parse = DomainAgentExecutor(
        id="parse_mapping",
        agent=MappingParser(runtime),
        task="Parse the mapping file linked to the ticket",
    )
    generate = DomainAgentExecutor(
        id="generate_yaml",
        agent=ConfigGenerator(runtime),
        task="Generate the delta-gen YAML config from the parsed mapping spec",
    )
    validate = DomainAgentExecutor(
        id="validate_schema",
        agent=PipelineValidator(runtime),
        task="Validate the generated YAML config against the delta-gen schema",
        final=True,
    )
    builder = WorkflowBuilder(
        name="mapping-validation-slice",
        start_executor=parse,
        checkpoint_storage=checkpoint_storage or InMemoryCheckpointStorage(),
        output_from=[validate],
    )
    builder.add_edge(parse, generate)
    builder.add_edge(generate, validate)
    return builder.build()


async def run_mapping_validation_workflow(
    runtime: AgentRuntime,
    context: AgentContext,
    *,
    checkpoint_storage: Any | None = None,
    checkpoint_id: str | None = None,
) -> AgentFrameworkState:
    """Run the migration slice and return its final typed state."""
    workflow = build_mapping_validation_workflow(
        runtime, checkpoint_storage=checkpoint_storage
    )
    final: AgentFrameworkState | None = None
    initial_message = None if checkpoint_id else AgentFrameworkState(context=context)
    async for event in workflow.run(
        initial_message,
        stream=True,
        checkpoint_id=checkpoint_id,
        checkpoint_storage=checkpoint_storage,
    ):
        if event.type == "output":
            final = event.data
    if final is None:
        raise RuntimeError("Agent Framework workflow completed without an output event")
    return final


@dataclass
class MappingValidationPathResult:
    """Comparable outcome from one orchestration path."""

    success: bool
    completed_steps: list[str]
    artifacts: dict[str, Any]
    error: str | None = None


@dataclass
class MappingValidationComparison:
    """Side-by-side evidence; never selects the production path itself."""

    classic: MappingValidationPathResult
    agent_framework: MappingValidationPathResult
    same_success: bool
    same_artifact_keys: bool
    same_artifact_values: bool
    same_yaml_contract: bool
    yaml_contracts: dict[str, dict[str, Any]]
    artifact_fingerprints: dict[str, dict[str, str]]

    @property
    def gate_passed(self) -> bool:
        return (
            self.same_success
            and self.same_artifact_keys
            and self.same_yaml_contract
        )


def _fingerprint(value: Any) -> str:
    try:
        import yaml

        if isinstance(value, str):
            parsed = yaml.safe_load(value)
            canonical = json.dumps(parsed, sort_keys=True, default=str)
        else:
            canonical = json.dumps(value, sort_keys=True, default=str)
    except Exception:  # noqa: BLE001 - evidence must survive malformed output
        canonical = str(value)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def yaml_contract(value: Any) -> dict[str, Any]:
    """Extract deterministic executable structure, ignoring prose/order noise."""
    try:
        import yaml

        parsed = yaml.safe_load(value) if isinstance(value, str) else value
    except Exception as exc:  # noqa: BLE001
        return {"valid_yaml": False, "error": str(exc)}
    if not isinstance(parsed, dict):
        return {"valid_yaml": False, "error": "top level is not a mapping"}
    sources = sorted(
        (
            str(source.get("name", "")),
            str(source.get("schema", "")),
            str(source.get("table", "")),
        )
        for source in parsed.get("sources", [])
        if isinstance(source, dict)
    )
    stages: list[dict[str, Any]] = []
    for stage in parsed.get("stages", []):
        if not isinstance(stage, dict):
            continue
        stages.append(
            {
                "name": str(stage.get("name", "")),
                "mode": str(stage.get("mode", "")),
                "stage_plugin": str(
                    (stage.get("extensions") or {}).get("stage_plugin", "")
                ),
                "columns": sorted(
                    str(column.get("name", ""))
                    for column in stage.get("columns", [])
                    if isinstance(column, dict)
                ),
            }
        )
    return {
        "valid_yaml": True,
        "name": parsed.get("name"),
        "layer": parsed.get("layer"),
        "target_schema": parsed.get("target_schema"),
        "load_mode": (
            ((parsed.get("policies") or {}).get("optimisation") or {}).get(
                "load_mode"
            )
        ),
        "sources": sources,
        "stages": stages,
    }


def score_yaml_contract(
    candidate: dict[str, Any], golden: dict[str, Any]
) -> dict[str, Any]:
    """Score required golden structure; extra candidate safeguards are allowed."""
    required: list[str] = []
    covered: list[str] = []
    for key in ("name", "layer", "target_schema", "load_mode"):
        requirement = f"{key}={golden.get(key)}"
        required.append(requirement)
        if candidate.get(key) == golden.get(key):
            covered.append(requirement)

    # Source aliases are local YAML variable names; schema/table determine the
    # executable lineage contract.
    candidate_sources = {
        tuple(source[1:3]) for source in candidate.get("sources", [])
    }
    for source in golden.get("sources", []):
        source_identity = tuple(source[1:3])
        requirement = f"source={source_identity}"
        required.append(requirement)
        if source_identity in candidate_sources:
            covered.append(requirement)

    candidate_stages = {
        stage.get("name"): stage for stage in candidate.get("stages", [])
    }
    for golden_stage in golden.get("stages", []):
        stage_name = golden_stage.get("name")
        requirement = f"stage={stage_name}"
        required.append(requirement)
        candidate_stage = candidate_stages.get(stage_name)
        if candidate_stage is not None:
            covered.append(requirement)
        for column in golden_stage.get("columns", []):
            column_requirement = f"stage={stage_name}.column={column}"
            required.append(column_requirement)
            if candidate_stage and column in candidate_stage.get("columns", []):
                covered.append(column_requirement)
    golden_stage_names = {
        stage.get("name") for stage in golden.get("stages", [])
    }
    unexpected_stages = sorted(
        name for name in candidate_stages if name not in golden_stage_names
    )
    missing = [requirement for requirement in required if requirement not in covered]
    return {
        "covered": len(covered),
        "required": len(required),
        "coverage": (len(covered) / len(required)) if required else 1.0,
        "missing": missing,
        "unexpected_stages": unexpected_stages,
        "passed": not missing and not unexpected_stages,
    }


async def _run_classic_mapping_validation(
    runtime: AgentRuntime,
    context: AgentContext,
) -> MappingValidationPathResult:
    from ..build.agents import ConfigGenerator, MappingParser, PipelineValidator

    steps = (
        ("parse_mapping", MappingParser(runtime), "Parse the mapping file linked to the ticket"),
        ("generate_yaml", ConfigGenerator(runtime), "Generate the delta-gen YAML config from the parsed mapping spec"),
        ("validate_schema", PipelineValidator(runtime), "Validate the generated YAML config against the delta-gen schema"),
    )
    completed: list[str] = []
    for step_id, agent, task in steps:
        result = await agent.execute(task=task, context=context)
        if not result.success:
            return MappingValidationPathResult(
                success=False,
                completed_steps=completed,
                artifacts=dict(context.artifacts),
                error=f"{step_id} failed: {result.error or 'no error detail'}",
            )
        context.artifacts.update(result.artifacts)
        completed.append(step_id)
    return MappingValidationPathResult(True, completed, dict(context.artifacts))


async def compare_mapping_validation_paths(
    runtime: AgentRuntime,
    context: AgentContext,
) -> MappingValidationComparison:
    """Run both paths from isolated copies of the same input context."""
    classic = await _run_classic_mapping_validation(runtime, deepcopy(context))
    try:
        framework_state = await run_mapping_validation_workflow(
            runtime, deepcopy(context)
        )
        framework = MappingValidationPathResult(
            success=True,
            completed_steps=list(framework_state.completed_steps),
            artifacts=dict(framework_state.context.artifacts),
        )
    except AgentFrameworkStepError as exc:
        framework = MappingValidationPathResult(False, [], {}, str(exc))

    common_keys = sorted(set(classic.artifacts) & set(framework.artifacts))
    fingerprints = {
        key: {
            "classic": _fingerprint(classic.artifacts[key]),
            "agent_framework": _fingerprint(framework.artifacts[key]),
        }
        for key in common_keys
    }
    yaml_contracts = {
        "classic": yaml_contract(classic.artifacts.get("yaml_config")),
        "agent_framework": yaml_contract(
            framework.artifacts.get("yaml_config")
        ),
    }
    return MappingValidationComparison(
        classic=classic,
        agent_framework=framework,
        same_success=classic.success == framework.success,
        same_artifact_keys=set(classic.artifacts) == set(framework.artifacts),
        same_artifact_values=all(
            pair["classic"] == pair["agent_framework"]
            for pair in fingerprints.values()
        ),
        same_yaml_contract=(
            yaml_contracts["classic"] == yaml_contracts["agent_framework"]
        ),
        yaml_contracts=yaml_contracts,
        artifact_fingerprints=fingerprints,
    )
