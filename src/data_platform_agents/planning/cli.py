"""`dp-plan` — propose an ADO backlog from an approved catalogue, then create it
on approval.

    dp-plan propose <catalog.yaml> [--out backlog.json] [--engagement NAME]
        Decompose the catalogue into a proposed backlog, print a preview, and
        write it to JSON. Never touches ADO.

    dp-plan apply <backlog.json> [--area-path PATH] [--dry-run] [--yes]
        The approval gate: create the proposed backlog in ADO. Refuses to create
        without --yes; --dry-run prints what would be created and stops.

The propose/apply split *is* the human-in-the-loop gate on the command line;
the website preview + button is the same gate with a UI.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path
from typing import Any

from ..discovery.repo._serde_catalog import load_file
from .ado import create_backlog_in_ado
from .planner import plan_backlog
from .render import render_backlog
from .schemas.backlog import ProposedBacklog


def _cmd_propose(args: argparse.Namespace) -> int:
    catalog = load_file(args.catalog)
    backlog = plan_backlog(catalog, engagement=args.engagement)
    print(render_backlog(backlog))

    out = args.out or args.catalog.with_suffix(".backlog.json")
    out.write_text(backlog.model_dump_json(indent=2), encoding="utf-8")
    print(f"Proposed backlog written to {out}")
    print(f"Review it, then create in ADO with:  dp-plan apply {out} --yes")
    return 0


def _ado_client() -> Any:  # pragma: no cover - constructs the real client
    from ..build.tools.ado_tools import ADOClient

    return ADOClient()


def _cmd_apply(args: argparse.Namespace) -> int:
    backlog = ProposedBacklog.model_validate_json(args.backlog.read_text(encoding="utf-8"))
    print(render_backlog(backlog))

    if args.dry_run:
        print("[dry-run] nothing created.")
        return 0
    if not args.yes:
        print("Refusing to create without approval. Re-run with --yes to confirm.")
        return 2

    refs = create_backlog_in_ado(backlog, _ado_client(), area_path=args.area_path)
    print(f"Created {len(refs)} work items in ADO.")
    return 0


def create_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="dp-plan",
        description="Plan an ADO backlog from an approved requirements catalogue.",
    )
    sub = parser.add_subparsers(dest="command")

    p_propose = sub.add_parser("propose", help="Propose a backlog (no ADO writes).")
    p_propose.add_argument("catalog", type=Path, help="Path to requirements-catalog.yaml")
    p_propose.add_argument("--out", type=Path, default=None, help="Where to write the backlog JSON")
    p_propose.add_argument("--engagement", default=None, help="Override the engagement name")
    p_propose.set_defaults(func=_cmd_propose)

    p_apply = sub.add_parser("apply", help="Create an approved backlog in ADO (the gate).")
    p_apply.add_argument("backlog", type=Path, help="Path to the proposed backlog JSON")
    p_apply.add_argument("--area-path", default=None, help="ADO area path (engagement context)")
    p_apply.add_argument("--dry-run", action="store_true", help="Print what would be created")
    p_apply.add_argument("--yes", action="store_true", help="Confirm creation (the approval)")
    p_apply.set_defaults(func=_cmd_apply)

    return parser


def main(argv: list[str] | None = None) -> int:
    parser = create_parser()
    args = parser.parse_args(argv)
    if not getattr(args, "func", None):
        parser.print_help()
        return 1
    return int(args.func(args))


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
