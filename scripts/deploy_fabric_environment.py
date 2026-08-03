"""Queue or resume the existing ADO developer workspace deployment pipeline."""

from __future__ import annotations

import argparse
import json
import sys
from dataclasses import asdict
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT / "src"))

from data_platform_agents.build.tools.ado_tools import ADOClient  # noqa: E402
from data_platform_agents.build.tools.environment_provisioning import (  # noqa: E402
    DEFAULT_PIPELINE,
    AzureDevOpsEnvironmentProvisioner,
    DeploymentStore,
    EnvironmentSpec,
)


def parser() -> argparse.ArgumentParser:
    value = argparse.ArgumentParser(description=__doc__)
    value.add_argument("--environment-id", required=True)
    value.add_argument("--branch", required=True)
    value.add_argument("--capacity-id")
    value.add_argument("--state", type=Path, required=True)
    value.add_argument("--pipeline", default=DEFAULT_PIPELINE)
    value.add_argument("--layers", default="bronze,silver,gold,log,reporting")
    value.add_argument("--reuse-existing-workspaces", action="store_true")
    value.add_argument("--shortcut-source", choices=("developer", "main"), default="developer")
    return value


def main() -> int:
    args = parser().parse_args()
    spec = EnvironmentSpec(
        environment_id=args.environment_id,
        source_branch=args.branch,
        capacity_id=args.capacity_id,
        layers=tuple(layer.strip() for layer in args.layers.split(",") if layer.strip()),
        reuse_existing_workspaces=args.reuse_existing_workspaces,
        shortcut_source=args.shortcut_source,
    )
    record = AzureDevOpsEnvironmentProvisioner(
        ADOClient(), pipeline_name=args.pipeline
    ).start_or_resume(spec, DeploymentStore(args.state))
    print(json.dumps(asdict(record), indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
