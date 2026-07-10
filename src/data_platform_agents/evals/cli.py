"""`dp-eval` — diff agent output against a golden reference.

    dp-eval catalog <actual.yaml> <golden.yaml>
        Diff a produced requirements catalogue against the golden reference (e.g.
        an engagement fixture's expected/requirements-catalog.yaml). Prints the
        report; exits 0 on PASS, 1 on FAIL.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from ..discovery.repo._serde_catalog import load_file
from .catalog_diff import diff_catalogs, render_diff


def _cmd_catalog(args: argparse.Namespace) -> int:
    actual = load_file(args.actual)
    golden = load_file(args.golden)
    diff = diff_catalogs(actual, golden)
    print(render_diff(diff))
    return 0 if diff.ok else 1


def create_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="dp-eval",
        description="Diff agent output against golden references.",
    )
    sub = parser.add_subparsers(dest="command")
    p = sub.add_parser("catalog", help="Diff a catalogue against a golden one.")
    p.add_argument("actual", type=Path, help="Produced requirements-catalog.yaml")
    p.add_argument("golden", type=Path, help="Golden requirements-catalog.yaml")
    p.set_defaults(func=_cmd_catalog)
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
