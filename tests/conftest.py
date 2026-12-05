"""Suite-wide setup: tier markers from directory, network guard, headless Qt."""

from __future__ import annotations

import os
from collections import Counter
from pathlib import Path

import pytest

from tests.support.netguard import install_network_guard

TIERS = ("smoke", "unit", "integration", "system", "perf", "stress", "torture", "security", "hil")
TESTS_DIR = Path(__file__).resolve().parent

# Must be set before any Qt import anywhere in the suite.
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

install_network_guard()


def _tier_of(item: pytest.Item) -> str | None:
    try:
        rel = Path(str(item.path)).resolve().relative_to(TESTS_DIR)
    except ValueError:
        return None
    return rel.parts[0] if rel.parts and rel.parts[0] in TIERS else None


def pytest_collection_modifyitems(config: pytest.Config, items: list[pytest.Item]) -> None:
    misplaced = []
    for item in items:
        tier = _tier_of(item)
        if tier is None:
            misplaced.append(item.nodeid)
            continue
        item.add_marker(getattr(pytest.mark, tier))
    if misplaced:
        raise pytest.UsageError(
            "tests must live under tests/<tier>/ with tier in "
            f"{TIERS}; misplaced: {', '.join(misplaced)}"
        )


_outcomes: Counter[tuple[str, str]] = Counter()


def pytest_runtest_logreport(report: pytest.TestReport) -> None:
    if report.when == "call" or (report.when == "setup" and report.outcome != "passed"):
        tier = next((t for t in TIERS if t in report.keywords), "?")
        _outcomes[(tier, report.outcome)] += 1


def pytest_terminal_summary(terminalreporter: pytest.TerminalReporter) -> None:
    if not _outcomes:
        return
    terminalreporter.section("per-tier summary")
    for tier in TIERS:
        row = {o: n for (t, o), n in _outcomes.items() if t == tier}
        if row:
            parts = ", ".join(f"{n} {o}" for o, n in sorted(row.items()))
            terminalreporter.write_line(f"{tier}: {parts}")


@pytest.fixture(autouse=True)
def _no_modal_close_prompts(monkeypatch: pytest.MonkeyPatch) -> None:
    """Windows closed by fixtures must never block on a modal: default to Discard / close anyway."""
    import sys

    mod = sys.modules.get("kerf.gui.main_window")
    if mod is not None:
        monkeypatch.setattr(mod.MainWindow, "_ask_unsaved", lambda _s: mod.CloseChoice.DISCARD)
        monkeypatch.setattr(mod.MainWindow, "_ask_close_during_job", lambda _s: True)
