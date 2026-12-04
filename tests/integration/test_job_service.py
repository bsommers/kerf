"""JobService is the only way to start a job: plan, transforms, preflight, gate, emit, run (4b)."""

# ruff: noqa: PT018

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from kerf.app.context import AppContext
from kerf.app.services import (
    JobOptions,
    JobService,
    LiveInfo,
    MachineSession,
    PreflightBlocked,
)
from kerf.core.assets import AssetStore
from kerf.core.document import Document
from kerf.core.errors import SafetyAckRequired
from kerf.core.machine import MachineProfile
from tests.support.appkit import FakeFarm, make_ctx, simple_doc
from tests.support.timebox import timebox  # noqa: F401  (autouse fixture)

LINES = ["G21", "G90", "M5 S0", "G1 X5 Y5 F1000 S0", "M5 S0"]


class Issue:
    def __init__(self, code: str, severity: str) -> None:
        self.code, self.severity, self.message = code, severity, code.lower()


class Stubs:
    """Records the order of pipeline steps; preflight verdict is configurable."""

    def __init__(self, issues: list[Issue] | None = None) -> None:
        self.issues = issues or []
        self.calls: list[str] = []
        self.live: list[LiveInfo] = []

    def preflight(
        self, plan: Any, doc: Document, jctx: Any, m: MachineProfile, fx: Any, live: Any
    ) -> Any:
        self.calls.append("preflight")
        self.live.append(live)
        return self.issues

    def emit(self, plan: Any, s_max: int, air: str) -> Iterator[str]:
        self.calls.append("emit")
        return iter(LINES)


def _machine(ctx: AppContext) -> MachineProfile:
    return ctx.config.get_machine("atomstack-a5")


def _service(tmp_path: Path, stubs: Stubs) -> tuple[FakeFarm, MachineSession, JobService]:
    farm = FakeFarm()
    ctx = make_ctx(tmp_path, farm)
    ms = MachineSession(ctx, "fake://", _machine(ctx))
    ms.__enter__()
    return (
        farm,
        ms,
        JobService(ctx, ms, preflight_fn=stubs.preflight, emit_fn=stubs.emit),
    )


@pytest.mark.case("L-03")
def test_block_issue_sends_nothing(tmp_path: Path) -> None:
    stubs = Stubs([Issue("OUT_OF_BED", "block")])
    farm, ms, js = _service(tmp_path, stubs)
    try:
        with pytest.raises(PreflightBlocked) as ei:
            js.start(simple_doc(), AssetStore(), JobOptions(), confirm_safety=True)
        assert [i.code for i in ei.value.issues] == ["OUT_OF_BED"]
        assert stubs.calls == ["preflight"]  # emit never ran
        assert farm.sent() == []
    finally:
        ms.__exit__(None, None, None)


@pytest.mark.case("L-03")
def test_missing_ack_refuses_even_with_clean_preflight(tmp_path: Path) -> None:
    stubs = Stubs()
    farm, ms, js = _service(tmp_path, stubs)
    try:
        with pytest.raises(SafetyAckRequired):
            js.start(simple_doc(), AssetStore(), JobOptions(), confirm_safety=False)
        assert not ms.controller.safety_ack
        assert "emit" not in stubs.calls
        assert farm.sent() == []
    finally:
        ms.__exit__(None, None, None)


@pytest.mark.case("L-03")
def test_ack_is_set_only_by_confirm_and_seen_by_preflight(tmp_path: Path) -> None:
    stubs = Stubs([Issue("AIR_MANUAL_REMINDER", "warn")])
    farm, ms, js = _service(tmp_path, stubs)
    try:
        assert not ms.controller.safety_ack
        run = js.start(simple_doc(), AssetStore(), JobOptions(), confirm_safety=True)
        assert stubs.live[0].safety_ack is True
        assert stubs.calls == ["preflight", "emit"]  # order: preflight, then emit
        assert [i.code for i in run.issues] == ["AIR_MANUAL_REMINDER"]  # warn does not block
        assert run.handle.wait(10) and run.handle.ok
        assert farm.sent() == LINES
    finally:
        ms.__exit__(None, None, None)


@pytest.mark.case("L-03")
def test_live_facts_come_from_the_controller(tmp_path: Path) -> None:
    stubs = Stubs()
    _, ms, js = _service(tmp_path, stubs)
    try:
        js.start(simple_doc(), AssetStore(), JobOptions(), confirm_safety=True).handle.wait(10)
        live = stubs.live[0]
        assert live.settings[30] == "1000" and live.state.value == "Idle"
    finally:
        ms.__exit__(None, None, None)


@pytest.mark.case("L-03")
def test_current_position_origin_uses_live_wpos(tmp_path: Path) -> None:
    stubs = Stubs()
    _, ms, js = _service(tmp_path, stubs)
    try:
        ms.controller.go_to(100, 100, 3000).result(5)
        opts = JobOptions(origin_mode="current_position")
        prepared = js.prepare(simple_doc(), AssetStore(), opts)
        assert prepared.plan.bounds is not None
        assert prepared.plan.bounds.x0 == pytest.approx(100.0, abs=0.5)
    finally:
        ms.__exit__(None, None, None)
