"""`kerf` command-line entry point. Subcommands arrive with Task 15 (plan §4.7)."""

from __future__ import annotations

import argparse
import sys
from collections.abc import Sequence

from kerf import __version__


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="kerf",
        description="GRBL laser engraving and cutting: design, plan, and run jobs.",
    )
    parser.add_argument("--version", action="version", version=f"kerf {__version__}")
    parser.add_subparsers(dest="command", metavar="<command>")
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(sys.argv[1:] if argv is None else list(argv))
    if args.command is None:
        parser.print_help()
        return 0
    parser.error(f"unknown command {args.command!r}")  # unreachable until subcommands exist


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
