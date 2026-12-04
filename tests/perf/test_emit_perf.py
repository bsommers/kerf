"""PERF-01: a 100k-segment vector job emits in under 2 s."""

from __future__ import annotations

import time

import pytest

from kerf.gcode.emit import EmitOptions, emit_gcode
from kerf.plan.ir import Move, Toolpath
from kerf.plan.job import JobPlan


@pytest.mark.case("PERF-01")
def test_emit_100k_segments_under_2s(capsys: pytest.CaptureFixture[str]) -> None:
    n = 100_000
    moves = [Move(0.0, 0.0, 0.0, None)]
    for i in range(1, n + 1):
        moves.append(Move((i % 400) * 0.37, (i // 400) * 0.011, ((i % 9) + 1) / 10, 3000.0))
    plan = JobPlan((Toolpath("L", "line", "M4", False, moves),), None, None, 0.0, ())
    opt = EmitOptions(s_max=1000, air="manual")
    t0 = time.perf_counter()
    count = sum(1 for _ in emit_gcode(plan, opt))
    dt = time.perf_counter() - t0
    with capsys.disabled():
        print(f"\nPERF-01: emitted {count} lines from {n} segments in {dt:.3f} s")
    assert count > n
    assert dt < 2.0
