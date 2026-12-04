"""Report which plan test-matrix IDs have a `@pytest.mark.case("<ID>")` test (plan §9).

Usage: python scripts/matrix_coverage.py [--plan PATH] [--tests DIR] [--strict]
Matrix IDs = first cell of §6 table rows, plus **bold** IDs after the §10 amendments heading.
--strict exits 1 if any ID is uncovered (enable once all tasks are done).
"""

from __future__ import annotations

import argparse
import ast
import re
import sys
from pathlib import Path

_ID = r"[A-Z]{1,4}-\d{2}"
_ROW = re.compile(rf"^\|\s*({_ID})\s*\|", re.MULTILINE)
_BOLD = re.compile(rf"\*\*({_ID})\*\*")
_ID_FULL = re.compile(rf"^{_ID}$")
_AMEND = "## 10. Review amendments"

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_PLAN = ROOT / "docs" / "specs" / "001-kerf-laser-app" / "plan.md"


def matrix_ids(plan_text: str) -> set[str]:
    ids = set(_ROW.findall(plan_text))
    _, sep, amendments = plan_text.partition(_AMEND)
    if sep:
        ids |= set(_BOLD.findall(amendments))
    return ids


def _case_ids(tree: ast.AST) -> set[str]:
    """IDs from real `@...mark.case("ID")` decorators (strings in test data don't count)."""
    ids: set[str] = set()
    for node in ast.walk(tree):
        if not isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef):
            continue
        for dec in node.decorator_list:
            if (
                isinstance(dec, ast.Call)
                and isinstance(dec.func, ast.Attribute)
                and dec.func.attr == "case"
                and dec.args
                and isinstance(dec.args[0], ast.Constant)
                and isinstance(dec.args[0].value, str)
                and _ID_FULL.match(dec.args[0].value)
            ):
                ids.add(dec.args[0].value)
    return ids


def covered_ids(tests_dir: Path) -> set[str]:
    found: set[str] = set()
    for path in tests_dir.rglob("*.py"):
        try:
            tree = ast.parse(path.read_text(encoding="utf-8"))
        except SyntaxError:
            continue  # fixture files may be deliberately broken
        found |= _case_ids(tree)
    return found


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--plan", type=Path, default=DEFAULT_PLAN)
    ap.add_argument("--tests", type=Path, default=ROOT / "tests")
    ap.add_argument("--strict", action="store_true")
    args = ap.parse_args(argv)

    wanted = matrix_ids(args.plan.read_text(encoding="utf-8"))
    have = covered_ids(args.tests)
    missing = sorted(wanted - have)
    unknown = sorted(have - wanted)
    print(f"matrix: {len(wanted) - len(missing)}/{len(wanted)} covered")
    if unknown:
        print(f"case markers not in plan: {', '.join(unknown)}")
    if missing and args.strict:
        print(f"uncovered: {', '.join(missing)}")
        return 1
    return 1 if unknown else 0


if __name__ == "__main__":
    sys.exit(main())
