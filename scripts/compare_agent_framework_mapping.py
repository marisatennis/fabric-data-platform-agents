"""Compare classic and Microsoft Agent Framework mapping slices on one input.

This is an evidence harness, not a production-path selector. It performs no
ADO or Fabric writes; both paths receive isolated copies of the same context.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
from pathlib import Path


REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT / "src"))

from data_platform_agents.core.agent_framework_workflow import (  # noqa: E402
    compare_mapping_validation_paths,
)
from data_platform_agents.core.base_agent import AgentContext  # noqa: E402
from data_platform_agents.core.runtime import AgentRuntime  # noqa: E402


def _path_summary(path_result):
    return {
        "success": path_result.success,
        "completed_steps": path_result.completed_steps,
        "artifact_keys": sorted(path_result.artifacts),
        "error": path_result.error,
    }


async def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("ticket_id")
    parser.add_argument("--table", required=True)
    parser.add_argument("--layer", choices=("silver", "gold"), required=True)
    parser.add_argument("--repo-path", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument(
        "--stack",
        type=Path,
        default=REPO_ROOT / "runs/kingsway-stack.json",
        help="Stack descriptor used to bind the validator to the target layer",
    )
    args = parser.parse_args()

    repo_path = args.repo_path.expanduser().resolve()
    if not repo_path.is_dir():
        parser.error(f"repo path does not exist: {repo_path}")
    output = args.output.expanduser().resolve()
    output.parent.mkdir(parents=True, exist_ok=True)
    if output.exists():
        parser.error(f"refusing to overwrite comparison evidence: {output}")

    stack_path = args.stack.expanduser().resolve()
    if not stack_path.is_file():
        parser.error(f"stack descriptor does not exist: {stack_path}")
    stack = json.loads(stack_path.read_text(encoding="utf-8"))
    try:
        os.environ["FABRIC_WORKSPACE_ID"] = stack["workspaces"][args.layer]
        os.environ["FABRIC_LAKEHOUSE_ID"] = stack["items"][args.layer]["lakehouse"]
    except KeyError as exc:
        parser.error(f"stack descriptor is missing {args.layer} binding: {exc}")

    runtime = AgentRuntime(config_path=REPO_ROOT / "config/settings.yaml")
    context = AgentContext(
        workflow_id=f"agent-framework-compare-{args.ticket_id}-{args.table}",
        ticket_id=args.ticket_id,
        artifacts={
            "repo_path": str(repo_path),
            "table_name": args.table,
            "layer": args.layer,
        },
        metadata={"no_external_writes": True, "comparison_mode": True},
    )
    comparison = await compare_mapping_validation_paths(runtime, context)
    report = {
        "ticket_id": args.ticket_id,
        "table": args.table,
        "layer": args.layer,
        "classic": _path_summary(comparison.classic),
        "agent_framework": _path_summary(comparison.agent_framework),
        "same_success": comparison.same_success,
        "same_artifact_keys": comparison.same_artifact_keys,
        "same_artifact_values": comparison.same_artifact_values,
        "same_yaml_contract": comparison.same_yaml_contract,
        "yaml_contracts": comparison.yaml_contracts,
        "artifact_fingerprints": comparison.artifact_fingerprints,
        "gate_passed": comparison.gate_passed,
        "model_usage": runtime.usage_snapshot(),
    }
    output.write_text(json.dumps(report, indent=2), encoding="utf-8")
    print(json.dumps(report, indent=2))
    return 0 if comparison.gate_passed else 1


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
