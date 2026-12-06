"""FakeGrbl live trace, head and mid-job speed change (the Virtual A5 data source)."""

from __future__ import annotations

from typing import Any

import pytest

from kerf.grbl.fake import FakeGrbl


class Clock:
    def __init__(self) -> None:
        self.t = 100.0

    def __call__(self) -> float:
        return self.t


def _fake(clock: Clock | None = None, *, scale: float = 1.0, **kw: Any) -> FakeGrbl:
    kw["settings"] = {22: "0", **kw.get("settings", {})}  # no homing alarm at start-up
    f = FakeGrbl(time_scale=scale, clock=clock or Clock(), **kw)
    f.open()
    return f


def _send(f: FakeGrbl, *lines: str) -> None:
    for line in lines:
        f.write(line.encode() + b"\n")


@pytest.mark.case("SIM-01")
def test_burn_power_is_a_fraction_of_s_max_and_rapids_are_zero() -> None:
    f = _fake(scale=0.0, settings={30: "1000"})
    _send(f, "G21 G90", "G0 X10 Y0", "M3 S250", "G1 X20 Y0 F6000", "M5", "G1 X30 Y0 F6000")
    idx, segs = f.trace_since(0)
    assert idx == 3
    assert [s.power for s in segs] == [0.0, 0.25, 0.0]
    assert (segs[1].x0, segs[1].x1) == (10.0, 20.0)


@pytest.mark.case("SIM-01")
def test_m4_burns_while_moving_and_s_is_clamped_to_one() -> None:
    f = _fake(scale=0.0, settings={30: "1000"})
    _send(f, "M4 S2000", "G1 X5 F6000", "S500", "G1 X9 F6000", "M5", "G1 X12 F6000")
    _, segs = f.trace_since(0)
    assert [s.power for s in segs] == [1.0, 0.5, 0.0]


@pytest.mark.case("SIM-01")
def test_laser_off_during_rapids_in_laser_mode_and_on_when_not() -> None:
    f = _fake(scale=0.0)
    _send(f, "M3 S500", "G0 X10")
    assert [s.power for s in f.trace_since(0)[1]] == [0.0]
    g = _fake(scale=0.0, settings={32: "0"})
    _send(g, "M3 S500", "G0 X10")
    assert [s.power for s in g.trace_since(0)[1]] == [0.5]


@pytest.mark.case("SIM-01")
def test_jog_never_burns() -> None:
    f = _fake(scale=0.0)
    _send(f, "M3 S900", "$J=G91 X5 F3000")
    assert [s.power for s in f.trace_since(0)[1]] == [0.0]


@pytest.mark.case("SIM-01")
def test_trace_clips_the_running_segment_and_head_follows() -> None:
    clock = Clock()
    f = _fake(clock, scale=1.0)
    _send(f, "M3 S1000", "G1 X60 F6000")  # 60 mm at 100 mm/s = 0.6 s
    clock.t += 0.3
    idx, segs = f.trace_since(0)
    assert idx == 0  # still running: returned again next time
    assert len(segs) == 1
    assert segs[0].x1 == pytest.approx(30.0)
    x, y, _z, power = f.head()
    assert (x, y, power) == (pytest.approx(30.0), 0.0, 1.0)
    clock.t += 1.0
    idx, segs = f.trace_since(idx)
    assert idx == 1
    assert segs[0].x1 == pytest.approx(60.0)
    assert f.trace_since(idx) == (1, [])
    assert f.head()[3] == 0.0


@pytest.mark.case("SIM-02")
def test_set_time_scale_mid_job_shortens_the_remaining_time() -> None:
    clock = Clock()
    f = _fake(clock, scale=1.0)
    _send(f, "G1 X100 F6000")  # 1.0 s at 1x
    clock.t += 0.5
    assert f.head()[0] == pytest.approx(50.0)
    f.set_time_scale(0.1)  # 10x: the remaining half second becomes 0.05 s
    assert f.time_scale == 0.1
    assert f.head()[0] == pytest.approx(50.0)  # position preserved across the change
    clock.t += 0.025
    assert f.head()[0] == pytest.approx(75.0)
    clock.t += 0.03
    assert f.head()[0] == pytest.approx(100.0)


@pytest.mark.case("SIM-02")
def test_set_time_scale_applies_to_queued_segments_and_later_moves() -> None:
    clock = Clock()
    f = _fake(clock, scale=1.0)
    _send(f, "G1 X10 F6000", "G1 X20 F6000")  # 0.1 s each
    f.set_time_scale(0.5)
    clock.t += 0.1  # 0.05 + 0.05
    assert f.head()[0] == pytest.approx(20.0)
    _send(f, "G1 X30 F6000")  # new move uses the new scale: 0.05 s
    clock.t += 0.06
    assert f.head()[0] == pytest.approx(30.0)


@pytest.mark.case("SIM-02")
def test_time_scale_zero_stays_instant() -> None:
    f = _fake(scale=0.0)
    _send(f, "G1 X50 F100")
    assert f.head()[0] == 50.0
    f.set_time_scale(0.0)
    assert f.head()[0] == 50.0


@pytest.mark.case("SIM-03")
def test_trace_cap_drops_oldest_but_indices_stay_monotonic() -> None:
    f = _fake(scale=0.0, trace_cap=16)
    for i in range(1, 101):
        _send(f, f"G1 X{i} F6000")
    idx, segs = f.trace_since(0)
    assert idx == 100  # absolute count of segments ever recorded
    assert 16 <= len(segs) < 100
    assert segs[-1].x1 == 100.0
    assert f.trace_since(idx) == (100, [])
    mid_idx, tail = f.trace_since(95)
    assert mid_idx == 100
    assert [s.x1 for s in tail] == [96.0, 97.0, 98.0, 99.0, 100.0]


@pytest.mark.case("SIM-03")
def test_soft_reset_ends_the_running_segment_at_the_head() -> None:
    clock = Clock()
    f = _fake(clock, scale=1.0)
    _send(f, "M3 S500", "G1 X100 F6000", "G1 X200 F6000")
    clock.t += 0.5
    f.write_realtime(b"\x18")
    idx, segs = f.trace_since(0)
    assert idx == 1
    assert segs[0].x1 == pytest.approx(50.0)
    clock.t += 5
    assert f.trace_since(idx) == (1, [])
