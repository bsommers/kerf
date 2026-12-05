"""Controller under transport faults: drops, garbling, stalls, callback errors (T-01..T-06)."""

from __future__ import annotations

import contextlib
import logging
import threading
import time
from collections.abc import Callable, Iterator
from typing import Any

import pytest

from kerf.core.errors import ConnectError
from kerf.grbl import controller as ctl_mod
from kerf.grbl.controller import (
    ConsoleLine,
    Controller,
    ControllerState,
    Disconnected,
    JobFinished,
    LineAcked,
)
from kerf.grbl.fake import FakeFaults, FakeGrbl
from kerf.grbl.transport import TransportWriteTimeout

S = ControllerState
SETUP_LINES = 2


class Rec:
    def __init__(self) -> None:
        self.events: list[Any] = []
        self._lock = threading.Lock()

    def __call__(self, ev: Any) -> None:
        with self._lock:
            self.events.append(ev)

    def snap(self) -> list[Any]:
        with self._lock:
            return list(self.events)

    def of(self, typ: type) -> list[Any]:
        return [e for e in self.snap() if isinstance(e, typ)]


def wait_until(pred: Callable[[], bool], timeout: float = 5.0) -> bool:
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if pred():
            return True
        time.sleep(0.005)
    return pred()


def lines(n: int) -> list[str]:
    out = [f"G1 X{i % 50} Y{(i * 7) % 40}" for i in range(n)]
    out[0] += " F6000"
    return out


class Rig:
    def __init__(
        self,
        *,
        faults: FakeFaults | None = None,
        cls: type[FakeGrbl] = FakeGrbl,
        on_event: Callable[[Any], None] | None = None,
    ) -> None:
        self.fake = cls({22: "0"}, 128, 0.0, faults=faults)
        self.rec = Rec()
        self.sink = on_event

        def cb(ev: Any) -> None:
            self.rec(ev)
            if self.sink is not None:
                self.sink(ev)

        self.ctl = Controller(lambda: self.fake, cb, 100.0)
        self.ctl.set_safety_ack(True)  # these tests stream jobs; the ack has its own tests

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
        with contextlib.suppress(Exception):
            r.ctl.disconnect()


@pytest.mark.case("T-01")
def test_transport_drop_mid_job(make_rig: Callable[..., Rig]) -> None:
    r = make_rig(faults=FakeFaults(drop_after_lines=SETUP_LINES + 20))
    r.ctl.connect()
    t0 = time.monotonic()
    h = r.ctl.run_job(lines(400), None)
    assert wait_until(lambda: bool(r.rec.of(Disconnected)), 2.0)
    assert time.monotonic() - t0 < 2.0
    assert r.ctl.state is S.DISCONNECTED
    assert h.wait(2.0)
    fin = r.rec.of(JobFinished)
    assert fin == [JobFinished(False, "disconnected")]
    assert h.ok is False


@pytest.mark.case("T-02")
@pytest.mark.parametrize("seed", [3, 11, 42])
def test_garbled_responses_never_misalign_silently(make_rig: Callable[..., Rig], seed: int) -> None:
    r = make_rig(faults=FakeFaults(garble_rate=0.01, seed=seed))
    try:
        r.ctl.connect()
    except ConnectError:
        return  # a garbled handshake is a clean refusal, not a silent misalignment
    n = 1500
    h = r.ctl.run_job(lines(n), None)
    assert h.wait(30), "job must finish or abort, never hang"
    assert r.fake.overflowed is False
    if h.ok:
        acks = [e.index for e in r.rec.of(LineAcked)]
        assert acks == list(range(n)), "a completed job acknowledged every line exactly once"
    else:
        assert "desync" in h.reason or "stopped" in h.reason or "disconnected" in h.reason
    fin = r.rec.of(JobFinished)
    assert len(fin) == 1


@pytest.mark.case("T-02")
def test_stray_ack_is_a_desync_that_resets_and_recovers(make_rig: Callable[..., Rig]) -> None:
    r = make_rig()
    r.ctl.connect()
    r.fake.write(b"\n")  # a blank line makes the fake answer "ok" that nobody is waiting for
    assert wait_until(
        lambda: any("desync" in e.text for e in r.rec.of(ConsoleLine) if e.direction == "warn"),
        3.0,
    )
    assert wait_until(lambda: "RT:RESET" in r.fake.log, 3.0)
    assert wait_until(lambda: r.ctl.state is S.READY, 3.0)
    h = r.ctl.run_job(lines(40), None)
    assert h.wait(10)
    assert h.ok is True


@pytest.mark.case("T-03")
def test_stalled_device_warns_stops_sending_and_stop_works(
    make_rig: Callable[..., Rig], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(ctl_mod, "STATUS_TIMEOUT_S", 0.3)
    monkeypatch.setattr(ctl_mod, "HOLD_TIMEOUT_S", 0.4)
    r = make_rig()
    r.ctl.connect()
    r.fake.faults = FakeFaults(stall_s=30.0)  # from now on no ack ever arrives in time
    h = r.ctl.run_job(lines(200), None)
    assert wait_until(lambda: any(e.direction == "warn" for e in r.rec.of(ConsoleLine)), 3.0), (
        "stalled device must raise a warning"
    )
    n = len(r.text_log())
    assert n - SETUP_LINES <= 15, "only what fits in the RX buffer may be in flight"
    time.sleep(0.4)
    assert len(r.text_log()) == n, "no new lines while nothing is acknowledged"
    assert r.fake.overflowed is False
    r.ctl.stop()
    assert h.wait(10)
    assert wait_until(lambda: r.ctl.state is S.READY, 5.0)
    assert h.reason == "stopped"
    assert "RT:RESET" in r.fake.log


@pytest.mark.case("T-04")
def test_exception_in_on_event_is_logged_and_swallowed(
    make_rig: Callable[..., Rig], caplog: pytest.LogCaptureFixture
) -> None:
    calls = {"n": 0}

    def explode(ev: Any) -> None:
        calls["n"] += 1
        if calls["n"] % 3 == 0:
            raise RuntimeError("listener bug")

    r = make_rig(on_event=explode)
    with caplog.at_level(logging.ERROR, logger="kerf.grbl.controller"):
        r.ctl.connect()
        h = r.ctl.run_job(lines(100), None)
        assert h.wait(10)
    assert h.ok is True
    assert r.ctl.state is S.READY
    assert any("on_event" in rec.getMessage() for rec in caplog.records)
    assert r.rec.of(JobFinished)  # events after the failures were still delivered
    r.ctl.set_safety_ack(True)  # each job uses the ack up
    assert r.ctl.run_job(lines(5), None).wait(5)


@pytest.mark.case("T-05")
def test_reset_during_run_aborts_job_and_clears_streamer(make_rig: Callable[..., Rig]) -> None:
    r = make_rig()
    r.ctl.connect()
    r.fake.faults = FakeFaults(stall_s=0.5)
    h = r.ctl.run_job(lines(200), None)
    assert wait_until(lambda: len(r.text_log()) > SETUP_LINES + 5, 3.0)
    r.fake.faults = FakeFaults()
    r.fake.write(b"\x18")  # board resets under us: banner mid-stream, in-flight acks lost
    assert h.wait(5)
    fin = r.rec.of(JobFinished)
    assert len(fin) == 1
    assert fin[0].ok is False
    assert "reset" in fin[0].reason
    assert wait_until(lambda: r.ctl.state is S.READY, 3.0)
    r.ctl.set_safety_ack(True)  # each job uses the ack up
    h2 = r.ctl.run_job(lines(60), None)  # a misaligned streamer would stall or desync here
    assert h2.wait(10)
    assert h2.ok is True
    assert r.fake.overflowed is False


class TimeoutOnWrite(FakeGrbl):
    """Behaves like SerialTransport after a write timeout: raises, then reports closed."""

    fail = False
    lines_only = False  # fail only G-code line writes, not single realtime bytes like "?"

    def write(self, data: bytes) -> None:
        if self.fail and (not self.lines_only or len(data) > 1):
            self.close()
            raise TransportWriteTimeout("serial write timed out")
        super().write(data)


@pytest.mark.case("T-06")
def test_line_write_timeout_disconnects(make_rig: Callable[..., Rig]) -> None:
    r = make_rig(cls=TimeoutOnWrite)
    r.ctl.connect()
    assert isinstance(r.fake, TimeoutOnWrite)
    # Only line writes fail: a status poll hitting the timeout first would disconnect (and
    # clear the safety ack) before run_job, a race Windows timing exposed.
    r.fake.lines_only = True
    r.fake.fail = True
    h = r.ctl.run_job(lines(50), None)
    assert wait_until(lambda: bool(r.rec.of(Disconnected)), 2.0)
    assert r.ctl.state is S.DISCONNECTED
    assert "timed out" in r.rec.of(Disconnected)[0].reason
    assert h.wait(2.0)
    assert r.rec.of(JobFinished) == [JobFinished(False, "disconnected")]


@pytest.mark.case("T-06")
def test_realtime_write_timeout_from_caller_thread_disconnects(
    make_rig: Callable[..., Rig],
) -> None:
    r = make_rig(cls=TimeoutOnWrite)
    r.ctl.connect()
    assert isinstance(r.fake, TimeoutOnWrite)
    r.fake.fail = True
    r.ctl.jog_cancel()  # must not raise into the caller
    assert wait_until(lambda: bool(r.rec.of(Disconnected)), 2.0)
    assert r.ctl.state is S.DISCONNECTED
