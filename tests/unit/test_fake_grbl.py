"""FakeGrbl simulator behaviour (GRBL 1.1 subset) and fault injection."""

# ruff: noqa: PT018
from __future__ import annotations

import pytest

from kerf.grbl.fake import FakeFaults, FakeGrbl
from kerf.grbl.protocol import (
    Alarm,
    Bracket,
    Error,
    GrblMsg,
    MachineState,
    Ok,
    Setting,
    Status,
    StatusReport,
    Welcome,
    parse_line,
)
from kerf.grbl.transport import TransportClosed


class Clock:
    def __init__(self) -> None:
        self.t = 100.0

    def __call__(self) -> float:
        return self.t


def drain(g: FakeGrbl) -> list[str]:
    out: list[str] = []
    while (line := g.readline(0)) is not None:
        out.append(line)
    return out


def send(g: FakeGrbl, text: str) -> list[GrblMsg]:
    g.write(text.encode() + b"\n")
    return [parse_line(x) for x in drain(g)]


def status(g: FakeGrbl) -> StatusReport:
    g.write(b"?")
    msgs = [parse_line(x) for x in drain(g)]
    assert len(msgs) == 1
    m = msgs[0]
    assert isinstance(m, Status)
    return m.report


def opened(settings: dict[int, str] | None = None, **kw: object) -> FakeGrbl:
    g = FakeGrbl({22: "0", **(settings or {})}, **kw)  # type: ignore[arg-type]
    g.open()
    drain(g)
    return g


def test_welcome_on_open_and_reset() -> None:
    g = FakeGrbl()
    assert not g.is_open
    g.open()
    assert g.is_open
    assert isinstance(parse_line(drain(g)[0]), Welcome)
    g.write(b"\x18")
    assert isinstance(parse_line(drain(g)[0]), Welcome)
    assert g.log[-1] == "RT:RESET"


def test_ok_and_unknown_word_error() -> None:
    g = opened()
    assert send(g, "G0 X1") == [Ok()]
    assert send(g, "Q5") == [Error(20)]
    assert send(g, "") == [Ok()]


def test_homing_disabled_error_5_and_enabled_homes() -> None:
    g = opened()
    assert send(g, "$H") == [Error(5)]
    h = FakeGrbl({22: "1"})
    h.open()
    drain(h)
    assert status(h).state is MachineState.ALARM
    assert send(h, "$H") == [Ok()]
    assert status(h).state is MachineState.IDLE


def test_dollar_dollar_and_info() -> None:
    g = opened({110: "6000"})
    msgs = send(g, "$$")
    assert Setting(110, "6000") in msgs
    assert msgs[-1] == Ok()
    info = send(g, "$I")
    assert Bracket("VER", "1.1f.fake:") in info
    assert Bracket("OPT", "V,15,128") in info
    gc = send(g, "$G")
    assert isinstance(gc[0], Bracket) and gc[0].kind == "GC"
    assert gc[-1] == Ok()


def test_opt_reports_rx_buffer() -> None:
    g = opened(rx_buffer=256)
    assert Bracket("OPT", "V,15,256") in send(g, "$I")


def test_setting_write_roundtrip() -> None:
    g = opened()
    assert send(g, "$30=1000") == [Ok()]
    assert Setting(30, "1000") in send(g, "$$")


def test_status_report_fields() -> None:
    g = opened()
    send(g, "G0 X5 Y7")
    r = status(g)
    assert r.state is MachineState.IDLE
    assert r.mpos is not None and (r.mpos.x, r.mpos.y) == (5.0, 7.0)
    assert r.rx_free == 128
    assert r.feed is not None


def test_wco_every_tenth_report() -> None:
    g = opened()
    has_wco = [status(g).wco is not None for _ in range(21)]
    assert [i for i, w in enumerate(has_wco) if w] == [0, 10, 20]


def test_g10_sets_wco() -> None:
    g = opened()
    send(g, "G0 X10 Y20")
    assert send(g, "G10 L20 P1 X0 Y0") == [Ok()]
    for _ in range(10):
        r = status(g)
        if r.wco is not None:
            break
    assert r.wco is not None and (r.wco.x, r.wco.y) == (10.0, 20.0)


def test_motion_takes_time_and_hold_resume() -> None:
    clock = Clock()
    g = FakeGrbl({22: "0"}, time_scale=1.0, clock=clock)
    g.open()
    drain(g)
    assert send(g, "G1 X100 F6000") == [Ok()]  # 100 mm at 100 mm/s = 1 s
    assert status(g).state is MachineState.RUN
    clock.t += 0.5
    r = status(g)
    assert r.mpos is not None and r.mpos.x == pytest.approx(50.0)
    g.write(b"!")
    r = status(g)
    assert r.state is MachineState.HOLD and r.substate == 0
    clock.t += 5
    r = status(g)
    assert r.mpos is not None and r.mpos.x == pytest.approx(50.0)
    g.write(b"~")
    assert status(g).state is MachineState.RUN
    clock.t += 0.6
    r = status(g)
    assert r.state is MachineState.IDLE
    assert r.mpos is not None and r.mpos.x == pytest.approx(100.0)
    assert "RT:HOLD" in g.log and "RT:RESUME" in g.log


def test_hold_substate_progresses() -> None:
    g = opened()
    g.write(b"!")
    drain(g)
    first = status(g)
    second = status(g)
    assert first.state is MachineState.HOLD and first.substate == 0
    assert second.state is MachineState.HOLD and second.substate == 1
    g.write(b"~")
    drain(g)
    assert status(g).state is MachineState.IDLE


def test_reset_during_motion_raises_alarm_3() -> None:
    clock = Clock()
    g = FakeGrbl({22: "0"}, time_scale=1.0, clock=clock)
    g.open()
    drain(g)
    send(g, "G1 X100 F600")
    g.write(b"\x18")
    msgs = [parse_line(x) for x in drain(g)]
    assert Alarm(3) in msgs
    assert any(isinstance(m, Welcome) for m in msgs)
    assert status(g).state is MachineState.ALARM


def test_reset_when_idle_no_alarm() -> None:
    g = opened()
    g.write(b"\x18")
    msgs = [parse_line(x) for x in drain(g)]
    assert not any(isinstance(m, Alarm) for m in msgs)


def test_alarm_blocks_gcode_and_unlock_clears() -> None:
    g = FakeGrbl({22: "1"})
    g.open()
    drain(g)
    assert send(g, "G0 X1") == [Error(9)]
    assert send(g, "$X") == [Ok()]
    assert status(g).state is MachineState.IDLE
    assert send(g, "G0 X1") == [Ok()]


def test_jog_state_rules_and_cancel() -> None:
    clock = Clock()
    g = FakeGrbl({22: "0"}, time_scale=1.0, clock=clock)
    g.open()
    drain(g)
    assert send(g, "$J=G91 X10 F600") == [Ok()]  # 1 s
    assert status(g).state is MachineState.JOG
    assert send(g, "$J=G91 X1 F600") == [Ok()]  # jog allowed while jogging
    g.write(b"\x85")
    assert status(g).state is MachineState.IDLE
    assert g.log.count("RT:JOG_CANCEL") == 1
    send(g, "G1 X50 F600")
    assert status(g).state is MachineState.RUN
    assert send(g, "$J=G91 X1 F600") == [Error(8)]


def test_spindle_stop_logged() -> None:
    g = opened()
    send(g, "M3 S500")
    g.write(b"\x9e")
    assert g.log[-1] == "RT:SPINDLE_STOP"
    drain(g)


def test_log_records_lines_and_realtime() -> None:
    g = opened()
    send(g, "G0 X1")
    g.write(b"?")
    g.write(b"!")
    drain(g)
    assert g.log == ["G0 X1", "RT:STATUS", "RT:HOLD"]


def test_realtime_between_line_bytes_and_partial_lines() -> None:
    g = opened()
    g.write(b"G0 X")
    g.write(b"?")
    g.write(b"3\n")
    msgs = [parse_line(x) for x in drain(g)]
    assert isinstance(msgs[0], Status)
    assert msgs[1] == Ok()
    assert g.log == ["RT:STATUS", "G0 X3"]


def test_overflow_detected_when_unacked_exceeds_buffer() -> None:
    g = opened(rx_buffer=32)
    line = b"G1 X1 Y1\n"  # 9 bytes; 3 unacked = 27 fits, 4 = 36 does not
    for _ in range(3):
        g.write(line)
    assert not g.overflowed
    g.write(line)
    assert g.overflowed
    assert g.overflow_events and g.overflow_events[0] > 32


def test_acks_free_the_buffer_and_realtime_is_free() -> None:
    g = opened(rx_buffer=32)
    line = b"G1 X1 Y1\n"
    for _ in range(10):
        g.write(line)
        drain(g)  # reading the ack frees its bytes
        for _ in range(20):
            g.write(b"?")  # realtime never counts
        drain(g)
    assert not g.overflowed


def test_rx_free_reflects_pending_bytes() -> None:
    g = opened(rx_buffer=64)
    g.write(b"G0 X1\n")  # 6 bytes pending until the ack is read
    g.write(b"?")
    lines = drain(g)
    status_line = next(x for x in lines if x.startswith("<"))
    m = parse_line(status_line)
    assert isinstance(m, Status) and m.report.rx_free == 58


def test_fault_drop_after_lines() -> None:
    g = FakeGrbl(faults=FakeFaults(drop_after_lines=2))
    g.open()
    drain(g)
    g.write(b"G0 X1\n")
    g.write(b"G0 X2\n")
    with pytest.raises(TransportClosed):
        g.readline(0)
    assert not g.is_open
    with pytest.raises(TransportClosed):
        g.write(b"G0 X3\n")


def test_fault_error_on_line() -> None:
    g = FakeGrbl({22: "0"}, faults=FakeFaults(error_on_line=2))
    g.open()
    drain(g)
    assert send(g, "G0 X1") == [Ok()]
    assert send(g, "G0 X2") == [Error(20)]
    assert send(g, "G0 X3") == [Ok()]


def test_fault_alarm_after_s() -> None:
    clock = Clock()
    g = FakeGrbl({22: "0"}, clock=clock, faults=FakeFaults(alarm_after_s=3.0))
    g.open()
    drain(g)
    assert drain(g) == []
    clock.t += 3.5
    assert [parse_line(x) for x in drain(g)] == [Alarm(1)]
    assert status(g).state is MachineState.ALARM
    assert drain(g) == []


def test_fault_stall_delays_responses() -> None:
    clock = Clock()
    g = FakeGrbl({22: "0"}, clock=clock, faults=FakeFaults(stall_s=2.0))
    g.open()
    clock.t += 5
    drain(g)
    g.write(b"G0 X1\n")
    assert g.readline(0) is None
    clock.t += 1.9
    assert g.readline(0) is None
    clock.t += 0.2
    assert g.readline(0) == "ok"


def test_fault_no_banner() -> None:
    g = FakeGrbl(faults=FakeFaults(no_banner=True))
    g.open()
    assert drain(g) == []
    g.write(b"\x18")
    assert drain(g) == []
    assert send(g, "$I")[-1] == Ok()  # still answers commands


def _garbled(seed: int) -> list[str]:
    g = FakeGrbl({22: "0"}, faults=FakeFaults(garble_rate=0.5, seed=seed))
    g.open()
    out = drain(g)
    for i in range(30):
        g.write(f"G0 X{i}\n".encode())
        out += drain(g)
    return out


def test_garble_is_deterministic_per_seed() -> None:
    a, b, c = _garbled(7), _garbled(7), _garbled(8)
    assert a == b
    assert a != c
    assert any(x not in ("ok",) and not x.startswith("Grbl") for x in a)
    assert "ok" in a


def test_garble_zero_rate_is_clean() -> None:
    assert set(_garbled_clean()) == {"ok"}


def _garbled_clean() -> list[str]:
    g = FakeGrbl({22: "0"})
    g.open()
    drain(g)
    out: list[str] = []
    for i in range(10):
        g.write(f"G0 X{i}\n".encode())
        out += drain(g)
    return out


def test_write_when_closed_raises() -> None:
    g = FakeGrbl()
    with pytest.raises(TransportClosed):
        g.write(b"?")
    g.open()
    g.close()
    with pytest.raises(TransportClosed):
        g.readline(0)
