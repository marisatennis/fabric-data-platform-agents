"""Evaluate a saved live comparison against an accepted golden YAML."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path


REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT / "src"))

from data_platform_agents.core.agent_framework_workflow import (  # noqa: E402
    score_yaml_contract,
    yaml_contract,
)


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--comparison", type=Path, required=True)
    parser.add_argument("--golden-yaml", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    if args.output.exists():
        parser.error(f"refusing to overwrite evidence: {args.output}")

    comparison = json.loads(args.comparison.read_text(encoding="utf-8"))
    golden = yaml_contract(args.golden_yaml.read_text(encoding="utf-8"))
    scores = {
        path: score_yaml_contract(comparison["yaml_contracts"][path], golden)
        for path in ("classic", "agent_framework")
    }
    promotion_gate_passed = (
        comparison["same_success"]
        and comparison["same_artifact_keys"]
        and scores["agent_framework"]["passed"]
        and scores["agent_framework"]["coverage"]
        >= scores["classic"]["coverage"]
    )
    evidence = {
        "comparison": str(args.comparison),
        "golden_yaml": str(args.golden_yaml),
        "golden_contract": golden,
        "scores": scores,
        "promotion_gate_passed": promotion_gate_passed,
    }
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(evidence, indent=2), encoding="utf-8")
    print(json.dumps(evidence, indent=2))
    return 0 if promotion_gate_passed else 1


if __name__ == "__main__":
    raise SystemExit(main())
