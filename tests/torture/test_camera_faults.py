"""Camera faults never crash the app: CameraLost, last frame kept (V-05)."""

from __future__ import annotations

import math
import threading
import time
from pathlib import Path

import numpy as np
import pytest

from kerf.app.camera_service import CameraEvent, CameraLost, CameraOpened, CameraService
from kerf.vision.source import CameraSource
from tests.support.appkit import make_ctx
from tests.support.fakecam import ScriptedCamera


def _frame(v: int) -> np.ndarray:
    return np.full((12, 16), v, np.uint8)


class Collector:
    def __init__(self) -> None:
        self.events: list[CameraEvent] = []
        self.frames: list[np.ndarray] = []
        self.lost = threading.Event()

    def on_event(self, e: CameraEvent) -> None:
        self.events.append(e)
        if isinstance(e, CameraLost):
            self.lost.set()

    def on_frame(self, f: np.ndarray) -> None:
        self.frames.append(f)


def _service(tmp_path: Path, cam: CameraSource, col: Collector, **kw: float | int) -> CameraService:
    return CameraService(
        make_ctx(tmp_path),
        source_factory=lambda _key: cam,
        on_frame=col.on_frame,
        on_event=col.on_event,
        retry_delay_s=0.0,
        **kw,  # type: ignore[arg-type]
    )


@pytest.mark.case("V-05")
@pytest.mark.parametrize(
    "fault",
    [None, RuntimeError("usb unplugged"), OSError("device gone"), np.zeros((4, 4), np.float32)],
)
def test_read_fault_emits_camera_lost_and_overlay_keeps_last_frame(
    tmp_path: Path, fault: object
) -> None:
    good = _frame(77)
    cam = ScriptedCamera([_frame(10), good, fault, fault, fault, _frame(200)])  # type: ignore[list-item]
    col = Collector()
    svc = _service(tmp_path, cam, col)
    svc.start()
    assert col.lost.wait(5)
    svc.stop()
    assert isinstance(col.events[0], CameraOpened)
    assert isinstance(col.events[-1], CameraLost)
    last = svc.overlay.last_live()
    assert last is not None
    assert np.array_equal(last, good)  # the overlay keeps the last good frame
    latest = svc.latest_frame()
    assert latest is not None
    assert np.array_equal(latest, good)
    assert cam.closed
    assert not svc.running


@pytest.mark.case("V-05")
def test_single_hiccup_is_tolerated(tmp_path: Path) -> None:
    cam = ScriptedCamera([_frame(1), None, _frame(2), None, None, _frame(3)], repeat_last=True)
    col = Collector()
    svc = _service(tmp_path, cam, col, max_failures=3)
    svc.start()
    deadline = time.monotonic() + 5
    while cam.i < len(cam.script) and time.monotonic() < deadline:
        time.sleep(0.01)
    time.sleep(0.05)
    svc.stop()
    assert not any(isinstance(e, CameraLost) for e in col.events)
    last = svc.overlay.last_live()
    assert last is not None
    assert int(last[0, 0]) == 3


@pytest.mark.case("V-05")
def test_open_failure_and_oversize_frames(tmp_path: Path) -> None:
    col = Collector()

    def boom(_key: str) -> CameraSource:
        raise OSError("no such device")

    svc = CameraService(make_ctx(tmp_path), source_factory=boom, on_event=col.on_event)
    svc.start()
    assert col.lost.wait(5)
    svc.stop()
    assert isinstance(col.events[-1], CameraLost)
    assert "cannot open" in col.events[-1].reason

    col2 = Collector()
    huge = np.zeros((9000, 4), np.uint8)  # beyond the frame bounds: treated as a bad read
    svc2 = _service(tmp_path, ScriptedCamera([huge]), col2)
    svc2.start()
    assert col2.lost.wait(5)
    svc2.stop()
    assert svc2.overlay.last_live() is None


@pytest.mark.case("V-05")
def test_frame_callback_is_throttled_and_survives_errors(tmp_path: Path) -> None:
    cam = ScriptedCamera([_frame(5)], repeat_last=True)
    col = Collector()

    def bad(_f: np.ndarray) -> None:
        raise RuntimeError("consumer bug")

    svc = CameraService(
        make_ctx(tmp_path), source_factory=lambda _k: cam, on_frame=bad, on_event=col.on_event
    )
    svc.start()
    time.sleep(0.3)
    assert svc.running  # a failing consumer does not stop the camera
    svc.stop()
    assert not svc.running

    col2 = Collector()
    svc2 = _service(tmp_path, ScriptedCamera([_frame(6)], repeat_last=True), col2)
    t0 = time.monotonic()
    svc2.start()
    time.sleep(0.55)
    svc2.stop()
    elapsed = time.monotonic() - t0  # a slow runner oversleeps; bound by the real time
    assert 1 <= len(col2.frames) <= math.floor(elapsed * 10) + 1  # <= 10 fps


@pytest.mark.case("V-05")
def test_stop_is_idempotent_and_restart_works(tmp_path: Path) -> None:
    col = Collector()
    cams = [ScriptedCamera([_frame(1)], repeat_last=True), ScriptedCamera([_frame(2)], True)]
    it = iter(cams)
    svc = CameraService(
        make_ctx(tmp_path), source_factory=lambda _k: next(it), on_event=col.on_event
    )
    svc.stop()  # before start: harmless
    svc.start()
    svc.start()  # already running: no second thread
    time.sleep(0.05)
    svc.stop()
    svc.stop()
    svc.start()
    time.sleep(0.05)
    svc.stop()
    assert [type(e) for e in col.events] == [CameraOpened, CameraOpened]
