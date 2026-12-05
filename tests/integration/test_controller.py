"""Controller against FakeGrbl: connect, jobs, stop, errors, console, fire, frame (C-01..C-21)."""

# ruff: noqa: PT018
from __future__ import annotations

import contextlib
import threading
import time
from collections.abc import Callable, Iterator
from typing import Any

import pytest

from kerf.core.errors import (
    BusyError,
    CapabilityError,
    ConnectError,
    ConsoleBlockedError,
    GrblCommandError,
    SafetyAckRequired,
)
from kerf.core.geometry import Rect
from kerf.core.machine import MachineProfile
from kerf.grbl import controller as ctl_mod
from kerf.grbl.controller import (
    AlarmEvent,
    Allowed,
    Blocked,
    ConsoleLine,
    Controller,
    ControllerState,
    Disconnected,
    GrblErrorEvent,
    JobFinished,
    LineAcked,
    StateChanged,
    StatusUpdated,
    console_filter,
)
from kerf.grbl.fake import FakeFaults, FakeGrbl
from kerf.grbl.protocol import Error, MachineState, Ok

S = ControllerState
SETUP_LINES = 2  # "$$" and "$I" sent by the handshake


class Rec:
    """Thread-safe event recorder."""

    def __init__(self) -> None:
        self.events: list[Any] = []
        self.times: list[float] = []
        self._lock = threading.Lock()

    def __call__(self, ev: Any) -> None:
        with self._lock:
            self.events.append(ev)
            self.times.append(time.monotonic())

    def snap(self) -> list[Any]:
        with self._lock:
            return list(self.events)

    def of(self, typ: type) -> list[Any]:
        return [e for e in self.snap() if isinstance(e, typ)]


def state_of(r: Rig) -> ControllerState:
    return r.ctl.state


def wait_until(pred: Callable[[], bool], timeout: float = 5.0) -> bool:
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if pred():
            return True
        time.sleep(0.005)
    return pred()


class FakeClock:
    def __init__(self) -> None:
        self.t = 1000.0

    def __call__(self) -> float:
        return self.t

    def advance(self, dt: float) -> None:
        self.t += dt


class SpyGrbl(FakeGrbl):
    """FakeGrbl that records the order of writes and delivered lines."""

    def __init__(self, *a: Any, **kw: Any) -> None:
        super().__init__(*a, **kw)
        self.trace: list[tuple[str, str]] = []

    def write(self, data: bytes) -> None:
        self.trace.append(("W", data.hex()))
        super().write(data)

    def readline(self, timeout_s: float) -> str | None:
        line = super().readline(timeout_s)
        if line is not None:
            self.trace.append(("R", line))
        return line


def profile(**kw: Any) -> MachineProfile:
    base: dict[str, Any] = {
        "id": "t",
        "name": "t",
        "vendor": "v",
        "model": "m",
        "bed_w_mm": 400,
        "bed_h_mm": 400,
    }
    return MachineProfile(**{**base, **kw})


class Rig:
    def __init__(
        self,
        *,
        settings: dict[int, str] | None = None,
        faults: FakeFaults | None = None,
        time_scale: float = 0.0,
        rx: int = 128,
        clock: Callable[[], float] | None = None,
        prof: MachineProfile | None = None,
        status_hz: float = 100.0,
        fake_cls: type[FakeGrbl] = FakeGrbl,
    ) -> None:
        self.fake = fake_cls({22: "0", **(settings or {})}, rx, time_scale, faults=faults)
        self.rec = Rec()
        kw: dict[str, Any] = {"profile": prof}
        if clock is not None:
            kw["clock"] = clock
        self.ctl = Controller(lambda: self.fake, self.rec, status_hz, **kw)

    def start(self, *, ack: bool = True) -> Rig:
        """Connect; jobs need the safety ack, so it is given unless a test is about the ack."""
        self.ctl.connect()
        self.ctl.set_safety_ack(ack)
        return self

    def text_log(self) -> list[str]:
        return [x for x in self.fake.log if not x.startswith("RT:")]


@pytest.fixture
def make_rig() -> Iterator[Callable[..., Rig]]:
    rigs: list[Rig] = []

    def make(**kw: Any) -> Rig:
        r = Rig(**kw)
        rigs.append(r)
        return r

    yield make
    for r in rigs:
        with contextlib.suppress(Exception):  # teardown must not mask the test result
            r.ctl.disconnect()


def moves(n: int, *, first_feed: bool = True) -> list[str]:
    out = [f"G1 X{i % 50} Y{(i * 7) % 40}" for i in range(n)]
    if first_feed:
        out[0] += " F6000"
    return out


# ---- C-01 connect -------------------------------------------------------------------------


@pytest.mark.case("C-01")
def test_connect_reads_welcome_settings_and_info(make_rig: Callable[..., Rig]) -> None:
    r = make_rig().start()
    assert r.ctl.state is S.READY
    assert r.fake.log[:SETUP_LINES] == ["$$", "$I"]
    assert r.ctl.settings()[30] == "1000"
    evs = r.rec.snap()
    states = [e.new for e in evs if isinstance(e, StateChanged)]
    assert states == [S.CONNECTING, S.READY]
    i_conn = next(i for i, e in enumerate(evs) if isinstance(e, StateChanged))
    i_welcome = next(
        i for i, e in enumerate(evs) if isinstance(e, ConsoleLine) and "Grbl" in e.text
    )
    i_ready = max(i for i, e in enumerate(evs) if isinstance(e, StateChanged))
    assert i_conn < i_welcome < i_ready
    assert wait_until(lambda: r.ctl.last_status is not None)


@pytest.mark.case("C-01")
def test_connect_with_homing_enabled_starts_in_alarm_then_unlock(
    make_rig: Callable[..., Rig],
) -> None:
    r = make_rig(settings={22: "1"}).start()
    assert r.ctl.state is S.ALARM
    r.ctl.unlock().result(5)
    assert wait_until(lambda: r.ctl.state is S.READY)
    assert "$X" in r.fake.log


@pytest.mark.case("C-01")
def test_reconnect_after_disconnect(make_rig: Callable[..., Rig]) -> None:
    r = make_rig().start()
    assert r.ctl.state is S.READY
    r.ctl.disconnect()
    assert state_of(r) is S.DISCONNECTED
    r.ctl.connect()
    assert state_of(r) is S.READY
    with pytest.raises(BusyError):
        r.ctl.connect()


# ---- C-02 job ---------------------------------------------------------------------------


@pytest.mark.case("C-02")
def test_5k_line_job_completes_in_order_without_overflow(make_rig: Callable[..., Rig]) -> None:
    r = make_rig().start()
    lines = ["; header"]
    for i, m in enumerate(moves(5000)):
        lines.append(m)
        if i % 100 == 0:
            lines.append("(a comment)")
    h = r.ctl.run_job(lines, None)
    assert h.wait(60)
    assert r.fake.overflowed is False
    assert r.fake.overflow_events == []
    assert h.progress() == (5000, 5000)
    evs = r.rec.snap()
    acks = [e.index for e in evs if isinstance(e, LineAcked)]
    assert len(acks) == 5000
    assert acks == sorted(acks) and len(set(acks)) == 5000
    assert acks[0] == 1  # source line 1 (line 0 is a comment)
    fin = [e for e in evs if isinstance(e, JobFinished)]
    assert fin == [JobFinished(True, "completed")]
    i_fin = max(i for i, e in enumerate(evs) if isinstance(e, JobFinished))
    i_last_ack = max(i for i, e in enumerate(evs) if isinstance(e, LineAcked))
    idle_after = [
        i
        for i, e in enumerate(evs)
        if isinstance(e, StatusUpdated) and e.report.state is MachineState.IDLE
        if i_last_ack < i < i_fin
    ]
    assert idle_after, "JobFinished must follow an Idle status report after the last ack"
    assert r.ctl.state is S.READY


@pytest.mark.case("C-02")
def test_job_finished_waits_for_idle_not_just_acks(make_rig: Callable[..., Rig]) -> None:
    r = make_rig(time_scale=1.0).start()
    h = r.ctl.run_job(["G1 X100 F6000"], 1)  # 1 s of motion in the fake
    assert h.wait(10)
    evs, times = r.rec.snap(), list(r.rec.times)
    i_ack = max(i for i, e in enumerate(evs) if isinstance(e, LineAcked))
    i_fin = max(i for i, e in enumerate(evs) if isinstance(e, JobFinished))
    assert times[i_fin] - times[i_ack] >= 0.6
    assert any(
        isinstance(e, StatusUpdated) and e.report.state is MachineState.RUN
        for e in evs[i_ack:i_fin]
    )


@pytest.mark.case("C-02")
def test_run_job_rejects_oversize_line_before_sending(make_rig: Callable[..., Rig]) -> None:
    r = make_rig().start()
    with pytest.raises(ValueError, match=r"."):
        r.ctl.run_job(["G1 X1 F100", "G1 " + "X" * 200], None)
    assert r.text_log() == ["$$", "$I"]
    assert r.ctl.state is S.READY
    h = r.ctl.run_job(["G1 X1 F100"], None)
    assert h.wait(5)


@pytest.mark.case("C-02")
def test_run_job_when_not_ready_is_busy(make_rig: Callable[..., Rig]) -> None:
    r = make_rig(time_scale=1.0).start()
    h = r.ctl.run_job(["G1 X300 F600"], 1)
    with pytest.raises(BusyError):
        r.ctl.run_job(["G0 X1"], 1)
    h.cancel()
    assert h.wait(10)


# ---- C-03 pause / resume / stop -----------------------------------------------------------


@pytest.mark.case("C-03")
def test_pause_resume_stop_sequence(make_rig: Callable[..., Rig]) -> None:
    r = make_rig(time_scale=1.0, fake_cls=SpyGrbl).start()
    assert isinstance(r.fake, SpyGrbl)
    h = r.ctl.run_job(["G1 X300 F600"], 1)
    assert wait_until(lambda: r.ctl.state is S.RUNNING)
    r.ctl.pause()
    assert wait_until(lambda: r.ctl.state is S.PAUSED)
    assert "RT:HOLD" in r.fake.log
    assert wait_until(
        lambda: r.ctl.last_status is not None and r.ctl.last_status.state is MachineState.HOLD
    )
    r.ctl.resume()
    assert wait_until(lambda: r.ctl.state is S.RUNNING)
    assert "RT:RESUME" in r.fake.log
    n_hold = r.fake.log.count("RT:HOLD")
    r.ctl.stop()
    assert h.wait(10)
    assert wait_until(lambda: r.ctl.state is S.READY)
    assert r.fake.log.count("RT:HOLD") == n_hold + 1
    assert r.fake.log.count("RT:RESET") == 1
    fin = r.rec.of(JobFinished)
    assert len(fin) == 1 and fin[0].ok is False and fin[0].reason == "stopped"
    assert r.rec.of(AlarmEvent) == []
    trace = r.fake.trace
    i_hold = max(i for i, t in enumerate(trace) if t == ("W", "21"))
    i_reset = next(i for i, t in enumerate(trace) if t == ("W", "18"))
    assert i_hold < i_reset
    assert any(t == ("W", "3f") for t in trace[i_hold:i_reset]), "polls ? until Hold:0"
    i_banner = next(
        i for i, t in enumerate(trace) if i > i_reset and t[0] == "R" and "Grbl" in t[1]
    )
    assert not [t for t in trace[i_reset + 1 : i_banner] if t[0] == "W"], (
        "nothing sent before banner"
    )
    # controller is usable again afterwards
    assert r.ctl.safety_ack is False  # the stopped job used the ack up
    r.ctl.set_safety_ack(True)
    h2 = r.ctl.run_job(["G1 X1 F600"], 1)
    assert h2.wait(10)


# ---- C-04 error mid-job ----------------------------------------------------------------


@pytest.mark.case("C-04")
@pytest.mark.parametrize("header_comments", [0, 3])
def test_error_mid_job_stops_and_reports_source_line(
    make_rig: Callable[..., Rig], header_comments: int
) -> None:
    r = make_rig(faults=FakeFaults(error_on_line=SETUP_LINES + 101)).start()
    lines = ["; c"] * header_comments + moves(300)
    h = r.ctl.run_job(lines, None)
    assert h.wait(10)
    errs = r.rec.of(GrblErrorEvent)
    assert len(errs) == 1
    assert errs[0].line_index == 100 + header_comments
    assert errs[0].code == 20
    assert errs[0].text
    fin = r.rec.of(JobFinished)
    assert len(fin) == 1 and fin[0].ok is False and "error:20" in fin[0].reason
    assert "RT:HOLD" in r.fake.log and "RT:RESET" in r.fake.log
    n = len(r.text_log())
    assert n < SETUP_LINES + 101 + 20  # only what was already in flight went out
    time.sleep(0.2)
    assert len(r.text_log()) == n
    assert wait_until(lambda: r.ctl.state is S.READY)


# ---- C-05 alarm --------------------------------------------------------------------------


@pytest.mark.case("C-05")
def test_alarm_mid_job_then_unlock(make_rig: Callable[..., Rig]) -> None:
    r = make_rig(time_scale=1.0, faults=FakeFaults(alarm_after_s=0.6)).start()
    h = r.ctl.run_job(["G1 X300 F600"], 1)
    assert h.wait(10)
    assert wait_until(lambda: r.ctl.state is S.ALARM)
    assert [e.code for e in r.rec.of(AlarmEvent)] == [1]
    fin = r.rec.of(JobFinished)
    assert len(fin) == 1 and fin[0].ok is False
    n_resume = r.fake.log.count("RT:RESUME")
    r.ctl.resume()
    time.sleep(0.1)
    assert r.fake.log.count("RT:RESUME") == n_resume
    assert r.ctl.state is S.ALARM
    r.ctl.set_safety_ack(True)  # the alarmed job used the ack up; give it to reach the busy check
    with pytest.raises(BusyError):
        r.ctl.run_job(["G0 X1"], 1)
    r.ctl.unlock().result(5)
    assert wait_until(lambda: r.ctl.state is S.READY)


# ---- C-06 jog ----------------------------------------------------------------------------


@pytest.mark.case("C-06")
def test_jog_and_cancel(make_rig: Callable[..., Rig]) -> None:
    r = make_rig().start()
    r.ctl.jog(1.5, -2.0, 1000)
    assert wait_until(lambda: "$J=G91 G21 X1.5 Y-2 F1000" in r.fake.log)
    r.ctl.jog_cancel()
    assert wait_until(lambda: "RT:JOG_CANCEL" in r.fake.log)


@pytest.mark.case("C-06")
def test_jog_ignored_while_running(make_rig: Callable[..., Rig]) -> None:
    r = make_rig(time_scale=1.0).start()
    h = r.ctl.run_job(["G1 X300 F600"], 1)
    assert wait_until(lambda: r.ctl.state is S.RUNNING)
    r.ctl.jog(1, 1, 1000)
    time.sleep(0.15)
    assert not [x for x in r.fake.log if x.startswith("$J=")]
    h.cancel()
    assert h.wait(10)


# ---- C-07 / C-21 home ----------------------------------------------------------------------


@pytest.mark.case("C-07")
@pytest.mark.parametrize(
    ("settings", "prof"),
    [
        ({22: "1"}, profile(has_homing=False)),
        ({22: "0"}, profile(has_homing=True)),
        ({22: "0"}, None),
    ],
)
def test_home_without_capability_raises_and_sends_nothing(
    make_rig: Callable[..., Rig], settings: dict[int, str], prof: MachineProfile | None
) -> None:
    r = make_rig(settings=settings, prof=prof).start()
    before = list(r.fake.log)
    with pytest.raises(CapabilityError):
        r.ctl.home()
    time.sleep(0.05)
    assert "$H" not in r.fake.log
    assert [x for x in r.fake.log if not x.startswith("RT:")] == [
        x for x in before if not x.startswith("RT:")
    ]


@pytest.mark.case("C-21")
def test_home_success_resolves_on_idle(make_rig: Callable[..., Rig]) -> None:
    r = make_rig(settings={22: "1"}, prof=profile(has_homing=True)).start()
    assert r.ctl.state is S.ALARM
    r.ctl.home().result(5)
    assert "$H" in r.fake.log
    assert wait_until(lambda: r.ctl.state is S.READY)
    assert r.ctl.last_status is not None


# ---- C-08 fire ---------------------------------------------------------------------------


@pytest.mark.case("C-08")
def test_fire_is_clamped_and_auto_off_on_fake_clock(make_rig: Callable[..., Rig]) -> None:
    clock = FakeClock()
    r = make_rig(clock=clock, prof=profile(fire_max_pct=1.0, fire_max_s=10.0)).start()
    r.ctl.set_safety_ack(True)
    r.ctl.fire(50.0, 60.0)
    assert wait_until(lambda: "M3 S10" in r.fake.log)
    clock.advance(9.5)
    time.sleep(0.15)
    assert r.text_log()[-1] == "M3 S10"
    clock.advance(1.0)
    assert wait_until(lambda: r.text_log()[-1] == "M5 S0")
    assert r.text_log()[SETUP_LINES:] == ["M3 S10", "M5 S0"]


@pytest.mark.case("C-08")
def test_fire_below_caps_and_manual_off(make_rig: Callable[..., Rig]) -> None:
    clock = FakeClock()
    r = make_rig(clock=clock, prof=profile(fire_max_pct=1.0, fire_max_s=10.0)).start()
    r.ctl.set_safety_ack(True)
    r.ctl.fire(0.5, 2.0)
    assert wait_until(lambda: "M3 S5" in r.fake.log)
    clock.advance(2.1)
    assert wait_until(lambda: r.text_log()[-1] == "M5 S0")
    r.ctl.fire(0.5, 2.0)
    assert wait_until(lambda: r.text_log()[-1] == "M3 S5")
    r.ctl.fire_off()
    assert wait_until(lambda: r.text_log()[-1] == "M5 S0")
    assert r.fake.log.count("M5 S0") == 2


@pytest.mark.case("C-08")
def test_laser_off_last_on_stop_and_disconnect_while_firing(make_rig: Callable[..., Rig]) -> None:
    r = make_rig(prof=profile()).start()
    r.ctl.set_safety_ack(True)
    r.ctl.fire(1.0, 5.0)
    assert wait_until(lambda: "M3 S10" in r.fake.log)
    r.ctl.stop()
    assert wait_until(lambda: r.text_log()[-1] == "M5 S0")
    r.ctl.fire(1.0, 5.0)
    assert wait_until(lambda: r.fake.log.count("M3 S10") == 2)
    r.ctl.disconnect()
    assert r.text_log()[-1] == "M5 S0"


# ---- C-09 frame --------------------------------------------------------------------------


@pytest.mark.case("C-09")
def test_frame_defaults_to_zero_power(make_rig: Callable[..., Rig]) -> None:
    r = make_rig(prof=profile()).start()
    r.ctl.set_safety_ack(True)
    r.ctl.frame(Rect(10, 10, 60, 40), 0.0, 3000).result(10)
    sent = r.text_log()[SETUP_LINES:]
    assert any(x.startswith("G0 X10 Y10") for x in sent)
    g1 = [x for x in sent if x.startswith("G1")]
    assert len(g1) == 4
    assert "S0" in g1[0]
    assert not [x for x in sent if "M3" in x or "M4" in x]
    assert not [x for x in sent if any(w.startswith("S") and w != "S0" for w in x.split())]
    assert sent[-1] == "M5 S0"
    assert r.ctl.state is S.READY


@pytest.mark.case("C-09")
def test_frame_power_is_clamped_to_profile_frame_power(make_rig: Callable[..., Rig]) -> None:
    r = make_rig(prof=profile(frame_power_pct=2.0)).start()
    r.ctl.set_safety_ack(True)
    r.ctl.frame(Rect(0, 0, 10, 10), 50.0, 3000).result(10)
    sent = r.text_log()[SETUP_LINES:]
    assert "M4 S20" in sent
    assert sent[-1] == "M5 S0"


# ---- C-10 console ------------------------------------------------------------------------


@pytest.mark.case("C-10")
def test_console_rejected_while_running_and_settings_refresh_when_ready(
    make_rig: Callable[..., Rig],
) -> None:
    r = make_rig(time_scale=1.0).start()
    h = r.ctl.run_job(["G1 X300 F600"], 1)
    with pytest.raises(BusyError):
        r.ctl.send_command("$$")
    h.cancel()
    assert h.wait(10)
    assert wait_until(lambda: r.ctl.state is S.READY)
    r.fake.settings[30] = "255"
    assert r.ctl.settings()[30] == "1000"
    msg = r.ctl.send_command("$$").result(5)
    assert isinstance(msg, Ok)
    assert r.ctl.settings()[30] == "255"
    r.fake.settings[30] = "500"
    assert r.ctl.refresh_settings().result(5)[30] == "500"


@pytest.mark.case("C-10")
def test_console_error_is_a_result_not_an_exception(make_rig: Callable[..., Rig]) -> None:
    r = make_rig().start()
    assert r.ctl.send_command("Q5").result(5) == Error(20)
    assert r.ctl.state is S.READY


# ---- C-12 console filter ------------------------------------------------------------------

ALWAYS_BLOCKED = ["$RST=#", "$rst=$", "$RST=*", "$N", "$N0=G54", "$100=250", "$32=1", "$ 30 = 5"]
GATED = [
    "M3 S100", "m4", "G0 X1", "G1 X1 F100", "S500", "G01X1", "g0x1", "M3S1000", "M04", "S0.5",
]  # fmt: skip
ALLOWED = [
    "$$", "$I", "$G", "$H", "$X", "$#", "$J=G91 G21 X1 F100", "G10 L20 P1 X0 Y0", "G21", "G90",
    "M5", "M5 S0", "S0", "G4 P1", "G54", "G21 (M3 in a comment)", "G91", "$30",
]  # fmt: skip


@pytest.mark.case("C-12")
@pytest.mark.parametrize("line", ALWAYS_BLOCKED)
@pytest.mark.parametrize("state", list(S))
@pytest.mark.parametrize("ack", [True, False])
def test_filter_always_blocks_settings_and_reset(line: str, state: S, ack: bool) -> None:
    assert isinstance(console_filter(line, state, ack), Blocked)


@pytest.mark.case("C-12")
@pytest.mark.parametrize("line", GATED)
@pytest.mark.parametrize("state", list(S))
@pytest.mark.parametrize("ack", [True, False])
def test_filter_gates_laser_and_motion(line: str, state: S, ack: bool) -> None:
    verdict = console_filter(line, state, ack)
    if ack and state is S.READY:
        assert isinstance(verdict, Allowed)
    else:
        assert isinstance(verdict, Blocked)
        assert verdict.reason


@pytest.mark.case("C-12")
@pytest.mark.parametrize("line", ALLOWED)
@pytest.mark.parametrize("ack", [True, False])
def test_filter_allows_benign(line: str, ack: bool) -> None:
    assert isinstance(console_filter(line, S.READY, ack), Allowed)


@pytest.mark.case("C-12")
@pytest.mark.parametrize("line", ["", "   ", "; only comment", "G0\x00X1", "G1 Xé"])
def test_filter_blocks_empty_and_control_chars(line: str) -> None:
    assert isinstance(console_filter(line, S.READY, True), Blocked)


@pytest.mark.case("C-12")
def test_send_command_applies_filter(make_rig: Callable[..., Rig]) -> None:
    r = make_rig().start(ack=False)
    for bad in ["$RST=#", "$N0=G54", "$100=1", "M3 S100", "G0 X1", "G1 X1 F10", "S10"]:
        with pytest.raises(ConsoleBlockedError):
            r.ctl.send_command(bad)
    assert r.text_log() == ["$$", "$I"]
    r.ctl.set_safety_ack(True)
    assert isinstance(r.ctl.send_command("G0 X1").result(5), Ok)
    assert "G0 X1" in r.fake.log
    with pytest.raises(ConsoleBlockedError):
        r.ctl.send_command("$RST=#")


# ---- C-13 safety ack ----------------------------------------------------------------------


@pytest.mark.case("C-13")
def test_fire_and_frame_require_ack(make_rig: Callable[..., Rig]) -> None:
    r = make_rig(prof=profile()).start(ack=False)
    before = list(r.fake.log)
    with pytest.raises(SafetyAckRequired):
        r.ctl.fire(1.0, 1.0)
    with pytest.raises(SafetyAckRequired):
        r.ctl.frame(Rect(0, 0, 1, 1), 0.0, 1000)
    time.sleep(0.05)
    assert r.fake.log[: len(before)] == before
    assert [x for x in r.fake.log if not x.startswith("RT:")] == ["$$", "$I"]
    r.ctl.set_safety_ack(True)
    assert r.ctl.safety_ack is True
    r.ctl.frame(Rect(0, 0, 1, 1), 0.0, 1000).result(10)
    r.ctl.set_safety_ack(False)
    with pytest.raises(SafetyAckRequired):
        r.ctl.fire(1.0, 1.0)


@pytest.mark.case("C-13")
def test_fire_when_busy_is_rejected(make_rig: Callable[..., Rig]) -> None:
    r = make_rig(time_scale=1.0, prof=profile()).start()
    r.ctl.set_safety_ack(True)
    h = r.ctl.run_job(["G1 X300 F600"], 1)
    with pytest.raises(BusyError):
        r.ctl.fire(1.0, 1.0)
    h.cancel()
    assert h.wait(10)


# ---- C-14 stop when idle ------------------------------------------------------------------


@pytest.mark.case("C-14")
def test_stop_when_idle_sends_m5_not_reset(make_rig: Callable[..., Rig]) -> None:
    r = make_rig().start()
    assert wait_until(lambda: r.ctl.last_status is not None)
    r.ctl.stop()
    assert wait_until(lambda: bool(r.text_log()) and r.text_log()[-1] == "M5 S0")
    time.sleep(0.05)
    assert "RT:RESET" not in r.fake.log
    assert "RT:HOLD" not in r.fake.log
    assert r.ctl.state is S.READY


# ---- C-15 controller thread exception -------------------------------------------------------


@pytest.mark.case("C-15")
def test_exception_in_controller_thread_runs_safe_stop(
    make_rig: Callable[..., Rig], monkeypatch: pytest.MonkeyPatch
) -> None:
    r = make_rig(time_scale=1.0).start()
    h = r.ctl.run_job(["G1 X300 F600"], 1)
    assert wait_until(lambda: r.ctl.state is S.RUNNING)

    def boom() -> None:
        raise RuntimeError("injected failure")

    monkeypatch.setattr(r.ctl, "_check_timers", boom)
    assert h.wait(10)
    assert wait_until(lambda: r.ctl.state is S.ERROR)
    assert "RT:HOLD" in r.fake.log and "RT:RESET" in r.fake.log
    fin = r.rec.of(JobFinished)
    assert len(fin) == 1 and fin[0].ok is False and "internal" in fin[0].reason
    assert r.rec.of(Disconnected)


# ---- C-16 disconnect while running ----------------------------------------------------------


@pytest.mark.case("C-16")
def test_disconnect_while_running_uses_safe_stop(make_rig: Callable[..., Rig]) -> None:
    r = make_rig(time_scale=1.0).start()
    h = r.ctl.run_job(["G1 X300 F600"], 1)
    assert wait_until(lambda: r.ctl.state is S.RUNNING)
    r.ctl.disconnect()
    assert r.ctl.state is S.DISCONNECTED
    assert "RT:HOLD" in r.fake.log and "RT:RESET" in r.fake.log
    assert not r.fake.is_open
    assert h.wait(2)
    evs = r.rec.snap()
    i_fin = next(i for i, e in enumerate(evs) if isinstance(e, JobFinished))
    i_disc = next(i for i, e in enumerate(evs) if isinstance(e, Disconnected))
    assert i_fin < i_disc
    assert r.rec.of(JobFinished)[0].ok is False


@pytest.mark.case("C-16")
def test_disconnect_when_idle_turns_laser_off_first(make_rig: Callable[..., Rig]) -> None:
    r = make_rig().start()
    assert wait_until(lambda: r.ctl.last_status is not None)
    r.ctl.disconnect()
    assert r.text_log()[-1] == "M5 S0"
    assert "RT:RESET" not in r.fake.log
    assert r.ctl.state is S.DISCONNECTED
    r.ctl.disconnect()  # idempotent


# ---- C-17 M3 hold ------------------------------------------------------------------------


@pytest.mark.case("C-17")
def test_hold_in_m3_job_sends_spindle_stop(make_rig: Callable[..., Rig]) -> None:
    r = make_rig(time_scale=1.0).start()
    h = r.ctl.run_job(["M3 S100", "G1 X300 F600"], 2)
    assert wait_until(lambda: r.ctl.state is S.RUNNING)
    r.ctl.pause()
    assert wait_until(lambda: "RT:SPINDLE_STOP" in r.fake.log)
    assert r.fake.log.index("RT:SPINDLE_STOP") > r.fake.log.index("RT:HOLD")
    r.ctl.resume()
    h.cancel()
    assert h.wait(10)


@pytest.mark.case("C-17")
def test_hold_in_m4_job_does_not_send_spindle_stop(make_rig: Callable[..., Rig]) -> None:
    r = make_rig(time_scale=1.0).start()
    h = r.ctl.run_job(["M4 S100", "G1 X300 F600"], 2)
    assert wait_until(lambda: r.ctl.state is S.RUNNING)
    r.ctl.pause()
    assert wait_until(lambda: r.ctl.state is S.PAUSED)
    time.sleep(0.2)
    assert "RT:SPINDLE_STOP" not in r.fake.log
    h.cancel()
    assert h.wait(10)


# ---- C-18 no banner ------------------------------------------------------------------------


@pytest.mark.case("C-18")
def test_no_banner_sends_crlf_then_info_and_proceeds(
    make_rig: Callable[..., Rig], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(ctl_mod, "BANNER_TIMEOUT_S", 0.3)
    r = make_rig(faults=FakeFaults(no_banner=True)).start()
    assert r.ctl.state is S.READY
    assert r.fake.log[:2] == ["", "$I"]
    assert "$$" in r.fake.log
    assert r.ctl.settings()[30] == "1000"
    assert r.ctl.run_job(moves(10), None).wait(5)


class SilentGrbl(FakeGrbl):
    """Opens fine but never answers anything."""

    def __init__(self, *a: Any, **kw: Any) -> None:
        super().__init__(*a, **kw)
        self.faults = FakeFaults(no_banner=True)

    def write(self, data: bytes) -> None:
        self.log.append(data.decode("latin-1"))


@pytest.mark.case("C-18")
def test_no_banner_and_no_response_fails_to_connect(
    make_rig: Callable[..., Rig], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(ctl_mod, "BANNER_TIMEOUT_S", 0.2)
    monkeypatch.setattr(ctl_mod, "HANDSHAKE_TIMEOUT_S", 0.3)
    r = make_rig(fake_cls=SilentGrbl)
    with pytest.raises(ConnectError):
        r.ctl.connect()
    assert r.ctl.state is S.DISCONNECTED
    assert not r.fake.is_open


# ---- C-19 / C-20 -------------------------------------------------------------------------


@pytest.mark.case("C-19")
def test_set_work_origin(make_rig: Callable[..., Rig]) -> None:
    r = make_rig().start()
    r.ctl.set_work_origin().result(5)
    assert "G10 L20 P1 X0 Y0" in r.fake.log


@pytest.mark.case("C-20")
def test_go_to_resolves_when_idle(make_rig: Callable[..., Rig]) -> None:
    r = make_rig(time_scale=1.0).start()
    t0 = time.monotonic()
    r.ctl.go_to(100.0, 0.0, 6000).result(10)  # 1 s of jog in the fake
    assert time.monotonic() - t0 >= 0.7
    assert "$J=G90 G21 X100 Y0 F6000" in r.fake.log
    assert wait_until(
        lambda: (
            r.ctl.last_status is not None
            and r.ctl.last_status.mpos is not None
            and abs(r.ctl.last_status.mpos.x - 100.0) < 1e-6
        )
    )


@pytest.mark.case("C-20")
def test_go_to_error_fails_future(make_rig: Callable[..., Rig]) -> None:
    r = make_rig(faults=FakeFaults(error_on_line=SETUP_LINES + 1)).start()
    with pytest.raises(GrblCommandError) as ei:
        r.ctl.go_to(10.0, 10.0, 1000.0).result(5)
    assert ei.value.code == 20
    with pytest.raises(ValueError, match=r"."):
        r.ctl.go_to(10.0, 10.0, 0.0)


@pytest.mark.case("C-20")
def test_go_to_rejected_while_running(make_rig: Callable[..., Rig]) -> None:
    r = make_rig(time_scale=1.0).start()
    h = r.ctl.run_job(["G1 X300 F600"], 1)
    with pytest.raises(BusyError):
        r.ctl.go_to(1, 1, 1000)
    h.cancel()
    assert h.wait(10)


@pytest.mark.case("C-13")
def test_run_job_requires_ack_and_sends_nothing(make_rig: Callable[..., Rig]) -> None:
    r = make_rig(prof=profile()).start(ack=False)
    with pytest.raises(SafetyAckRequired):
        r.ctl.run_job(["M4 S100", "G1 X10 F600", "M5 S0"], 3)
    time.sleep(0.05)
    assert r.text_log() == ["$$", "$I"]  # only status polls went out since connect
    assert r.ctl.state is not ControllerState.RUNNING
    r.ctl.set_safety_ack(True)
    assert r.ctl.run_job(["G1 X1 F600"], 1).wait(10)
    r.ctl.set_safety_ack(False)
    with pytest.raises(SafetyAckRequired):
        r.ctl.run_job(["G1 X2 F600"], 1)


@pytest.mark.case("C-13")
def test_each_job_uses_up_the_ack(make_rig: Callable[..., Rig]) -> None:
    r = make_rig(prof=profile()).start()
    seen: list[bool] = []

    def spy(ev: Any) -> None:
        if isinstance(ev, JobFinished):
            seen.append(r.ctl.safety_ack)
        r.rec(ev)

    r.ctl._on_event = spy  # see the ack at the moment JobFinished is delivered
    assert r.ctl.run_job(["G1 X1 F600"], 1).wait(10)  # finished normally
    assert r.ctl.safety_ack is False
    assert seen == [False]  # already off when JobFinished is delivered
    with pytest.raises(SafetyAckRequired):
        r.ctl.run_job(["G1 X2 F600"], 1)
    with pytest.raises(SafetyAckRequired):
        r.ctl.fire(1.0, 1.0)


@pytest.mark.case("C-13")
def test_stopped_job_uses_up_the_ack(make_rig: Callable[..., Rig]) -> None:
    r = make_rig(time_scale=1.0, prof=profile()).start()
    h = r.ctl.run_job(["G1 X300 F600"], 1)
    assert wait_until(lambda: r.ctl.state is S.RUNNING)
    r.ctl.stop()
    assert h.wait(10) and h.ok is False
    assert r.ctl.safety_ack is False


@pytest.mark.case("C-13")
def test_frame_keeps_the_ack_and_disconnect_clears_it(make_rig: Callable[..., Rig]) -> None:
    r = make_rig(prof=profile()).start()
    r.ctl.frame(Rect(0, 0, 1, 1), 0.0, 1000).result(10)
    assert r.ctl.safety_ack is True  # framing is part of getting ready to burn
    r.ctl.disconnect()
    assert wait_until(lambda: r.ctl.state is S.DISCONNECTED)
    assert r.ctl.safety_ack is False
