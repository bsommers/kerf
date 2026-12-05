"""C-11: random public API calls from four threads while a job runs."""

from __future__ import annotations

import contextlib
import random
import threading
import time
from collections.abc import Callable
from concurrent.futures import CancelledError, Future
from typing import Any

import pytest

from kerf.core.errors import KerfError
from kerf.core.geometry import Rect
from kerf.core.machine import MachineProfile
from kerf.grbl.controller import (
    Controller,
    ControllerState,
    JobFinished,
    JobHandle,
)
from kerf.grbl.fake import FakeGrbl

N_THREADS = 4
CALLS_PER_THREAD = 250
DEADLINE_S = 30.0


def wait_until(pred: Callable[[], bool], timeout: float) -> bool:
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if pred():
            return True
        time.sleep(0.01)
    return pred()


@pytest.mark.case("C-11")
@pytest.mark.parametrize("seed", [1, 2])
def test_random_api_calls_from_four_threads(seed: int) -> None:
    fake = FakeGrbl({22: "0"}, 128, 0.01)
    events: list[Any] = []
    ev_lock = threading.Lock()

    def on_event(ev: Any) -> None:
        with ev_lock:
            events.append(ev)

    prof = MachineProfile(
        id="t", name="t", vendor="v", model="m", bed_w_mm=400, bed_h_mm=400, has_homing=False
    )
    ctl = Controller(lambda: fake, on_event, 50.0, profile=prof)
    ctl.connect()
    ctl.set_safety_ack(True)
    futures: list[Future[Any]] = []
    handles: list[JobHandle] = []
    errors: list[BaseException] = []

    def job_lines() -> list[str]:
        return ["G1 X0 Y0 F6000"] + [f"G1 X{i % 30} Y{(i * 3) % 30}" for i in range(150)]

    def make_calls(rng: random.Random) -> list[Callable[[], Any]]:
        start_job = lambda: handles.append(ctl.run_job(job_lines(), None))  # noqa: E731
        return [
            start_job,
            start_job,
            start_job,
            start_job,
            ctl.pause,
            ctl.pause,
            ctl.resume,
            ctl.resume,
            ctl.stop,
            ctl.jog_cancel,
            lambda: ctl.jog(rng.uniform(-5, 5), rng.uniform(-5, 5), 3000),
            lambda: futures.append(ctl.send_command(rng.choice(["$$", "$G", "$I"]))),
            lambda: futures.append(ctl.send_command(rng.choice(["M3 S10", "$RST=#", "G0 X1"]))),
            lambda: futures.append(ctl.go_to(rng.uniform(0, 20), rng.uniform(0, 20), 4000)),
            lambda: futures.append(ctl.home()),
            lambda: futures.append(ctl.unlock()),
            lambda: futures.append(ctl.set_work_origin()),
            lambda: futures.append(ctl.refresh_settings()),
            lambda: ctl.fire(1.0, 0.1),
            lambda: ctl.fire_off(),
            lambda: futures.append(ctl.frame(Rect(0, 0, 5, 5), 0.0, 3000)),
            lambda: ctl.set_safety_ack(rng.random() < 0.5),
            lambda: (ctl.settings(), ctl.state, ctl.last_status),
            lambda: [h.progress() for h in list(handles)[-3:]],
        ]

    def worker(tid: int) -> None:
        rng = random.Random(seed * 100 + tid)  # noqa: S311 - deterministic test RNG
        calls = make_calls(rng)
        try:
            for _ in range(CALLS_PER_THREAD):
                fn = rng.choice(calls)
                with contextlib.suppress(KerfError, ValueError):
                    fn()
                time.sleep(rng.uniform(0.0, 0.006))
        except BaseException as exc:  # recorded and asserted below
            errors.append(exc)

    threads = [threading.Thread(target=worker, args=(i,), daemon=True) for i in range(N_THREADS)]
    t0 = time.monotonic()
    for t in threads:
        t.start()
    for t in threads:
        t.join(DEADLINE_S)
    assert not any(t.is_alive() for t in threads), "deadlock: worker threads still running"
    assert time.monotonic() - t0 < DEADLINE_S
    assert errors == []

    # quiesce: stop everything and demand a usable controller again
    ctl.set_safety_ack(False)
    ctl.stop()
    results: list[Any] = []

    def settled() -> bool:
        try:
            results.append(ctl.send_command("$$").result(10))
        except (KerfError, CancelledError):
            ctl.stop()
            return False
        return True

    assert wait_until(settled, 30.0), ctl.state
    assert wait_until(lambda: ctl.state is ControllerState.READY, 5.0), ctl.state
    assert fake.overflowed is False, fake.overflow_events

    # every future handed out finished (result, error or cancelled)
    deadline = time.monotonic() + 15.0
    for f in list(futures):
        left = max(0.0, deadline - time.monotonic())
        with contextlib.suppress(KerfError, CancelledError):
            f.result(left)
    # every started job finished exactly once, progress never exceeded its total
    assert all(h.wait(15.0) for h in handles)
    for h in handles:
        done, total = h.progress()
        assert total is None or done <= total
    with ev_lock:
        fin = [e for e in events if isinstance(e, JobFinished)]
    assert len(handles) >= 3, "the stress run must actually start jobs"
    assert fin, "at least one job must have finished"
    assert len(fin) <= len(handles)
    ctl.disconnect()
    assert ctl.state is ControllerState.DISCONNECTED
    assert fake.overflowed is False
