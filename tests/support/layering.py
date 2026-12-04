"""Static check: Qt (PySide6) may only be imported from GUI packages (plan §3, §5.5)."""

from __future__ import annotations

import ast
from pathlib import Path

ALLOWED_QT_PACKAGES = frozenset({"gui", "qtbridge"})
_QT = "PySide6"


def _is_qt(name: str | None) -> bool:
    return name is not None and (name == _QT or name.startswith(_QT + "."))


def _qt_lines(tree: ast.AST) -> list[int]:
    lines = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import) and any(_is_qt(a.name) for a in node.names):
            lines.append(node.lineno)
        elif isinstance(node, ast.ImportFrom) and node.level == 0 and _is_qt(node.module):
            lines.append(node.lineno)
        elif isinstance(node, ast.Call) and node.args:
            func = node.func
            name = func.attr if isinstance(func, ast.Attribute) else getattr(func, "id", None)
            arg = node.args[0]
            if (
                name in {"import_module", "__import__"}
                and isinstance(arg, ast.Constant)
                and isinstance(arg.value, str)
                and _is_qt(arg.value)
            ):
                lines.append(node.lineno)
    return sorted(lines)


def qt_import_violations(package_root: Path, allowed: set[str] | frozenset[str]) -> list[str]:
    """Return "relpath:line" for each Qt import outside an allowed top-level subpackage.

    Files that do not parse are reported as "relpath:0 (syntax error)" so they cannot hide imports.
    """
    out: list[str] = []
    for path in sorted(package_root.rglob("*.py")):
        rel = path.relative_to(package_root)
        if rel.parts and rel.parts[0] in allowed:
            continue
        try:
            tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        except SyntaxError:
            out.append(f"{rel.as_posix()}:0 (syntax error)")
            continue
        out.extend(f"{rel.as_posix()}:{n}" for n in _qt_lines(tree))
    return out
