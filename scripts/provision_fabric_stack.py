"""Create or tear down an isolated Fabric workspace stack.

Authentication uses DefaultAzureCredential. No tenant, capacity, principal, or
repository values are embedded in this script.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
from dataclasses import asdict
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT / "src"))

from data_platform_agents.build.tools.fabric_provisioning import (  # noqa: E402
    DEFAULT_LAYERS,
    FabricStackProvisioner,
    ManifestStore,
    StackSpec,
)
from data_platform_agents.build.tools.fabric_tools import FabricClient  # noqa: E402


def parser() -> argparse.ArgumentParser:
    value = argparse.ArgumentParser(description=__doc__)
    commands = value.add_subparsers(dest="command", required=True)
    provision = commands.add_parser("provision")
    provision.add_argument("--stack-id", required=True)
    provision.add_argument("--capacity-id", required=True)
    provision.add_argument("--manifest", type=Path, required=True)
    provision.add_argument("--layers", default=",".join(DEFAULT_LAYERS))
    provision.add_argument("--principal", action="append", default=[])
    provision.add_argument(
        "--role", choices=("Admin", "Member", "Contributor", "Viewer"), default="Member"
    )
    teardown = commands.add_parser("teardown")
    teardown.add_argument("--manifest", type=Path, required=True)
    teardown.add_argument("--confirm", required=True)
    recover = commands.add_parser("recover")
    recover.add_argument("--stack-id", required=True)
    recover.add_argument("--capacity-id", required=True)
    recover.add_argument("--manifest", type=Path, required=True)
    recover.add_argument("--layers", default=",".join(DEFAULT_LAYERS))
    recover.add_argument("--confirm", required=True)
    bootstrap = commands.add_parser("bootstrap-items")
    bootstrap.add_argument("--manifest", type=Path, required=True)
    bootstrap.add_argument(
        "--layer-root",
        action="append",
        required=True,
        metavar="LAYER=PATH",
        help="repeat for each layer whose immediate item directories should be uploaded",
    )
    recover_items = commands.add_parser("recover-items")
    recover_items.add_argument("--manifest", type=Path, required=True)
    recover_items.add_argument("--layer-root", action="append", required=True)
    recover_items.add_argument("--confirm", required=True)
    return value


async def run(args: argparse.Namespace) -> int:
    # Workspace CRUD is tenant-level; FabricClient's default workspace is not
    # used by these calls. A non-secret sentinel keeps its existing constructor
    # contract intact.
    provisioner = FabricStackProvisioner(FabricClient(workspace_id="provisioning-only"))
    store = ManifestStore(args.manifest)
    if args.command in {"provision", "recover"}:
        layers = tuple(layer.strip() for layer in args.layers.split(",") if layer.strip())
        spec = StackSpec(
            stack_id=args.stack_id,
            capacity_id=args.capacity_id,
            layers=layers,
            principals=tuple(getattr(args, "principal", ())),
            principal_role=getattr(args, "role", "Member"),
        )
        if args.command == "provision":
            manifest = await provisioner.provision(spec, store)
        else:
            manifest = await provisioner.recover_created_stack(
                spec, store, confirmation=args.confirm
            )
    elif args.command in {"bootstrap-items", "recover-items"}:
        layer_roots: dict[str, Path] = {}
        for value in args.layer_root:
            layer, separator, path = value.partition("=")
            if not separator or not layer.strip() or not path.strip():
                raise ValueError("--layer-root must use LAYER=PATH")
            if layer in layer_roots:
                raise ValueError(f"duplicate layer root: {layer}")
            layer_roots[layer] = Path(path)
        if args.command == "bootstrap-items":
            manifest = await provisioner.bootstrap_items(store, layer_roots)
        else:
            manifest = await provisioner.recover_created_items(
                store, layer_roots, confirmation=args.confirm
            )
    else:
        manifest = await provisioner.teardown(store, confirmation=args.confirm)
    print(json.dumps(asdict(manifest), indent=2, sort_keys=True))
    return 0


def main() -> int:
    return asyncio.run(run(parser().parse_args()))


if __name__ == "__main__":
    raise SystemExit(main())
