"""CameraService: a camera on its own thread, calibration persistence and the alignment workflow.

Threading (plan §5): the camera thread never touches Qt. It calls the plain callbacks given to
``CameraService``; the GUI wraps them in Qt signals, which queue to the main thread.
Persistence lives under ``<config dir>/cameras/<camera_key>.json`` (Task 21 owns it).
"""

from __future__ import annotations

import contextlib
import hashlib
import logging
import re
import threading
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Final

import numpy as np
from pydantic import ValidationError

from kerf.app.context import AppContext
from kerf.app.services import JobOptions, JobService, RunningJob
from kerf.core.assets import AssetStore
from kerf.core.atomic import atomic_write
from kerf.core.camera import BedAlignment, CameraCalibration, LensCalibration
from kerf.core.config import ConfigError
from kerf.core.geometry import Pt
from kerf.vision.align import solve_alignment
from kerf.vision.lens import calibrate_lens
from kerf.vision.overlay import OverlayState
from kerf.vision.source import CameraSource, check_frame
from kerf.vision.targets import alignment_targets, target_points

log = logging.getLogger(__name__)

DEFAULT_CAMERA_KEY: Final[str] = "opencv:0:default"
MAX_FPS: Final[float] = 10.0


@dataclass(frozen=True, slots=True)
class CameraOpened:
    pass


@dataclass(frozen=True, slots=True)
class CameraLost:
    reason: str


CameraEvent = CameraOpened | CameraLost
SourceFactory = Callable[[str], CameraSource]


def _file_stem(key: str) -> str:
    safe = re.sub(r"[^A-Za-z0-9._-]", "_", key)[:48].strip(".") or "camera"
    return f"{safe}-{hashlib.sha256(key.encode()).hexdigest()[:8]}"


class CameraService:
    def __init__(
        self,
        ctx: AppContext,
        *,
        source_factory: SourceFactory | None = None,
        on_frame: Callable[[np.ndarray], None] | None = None,
        on_event: Callable[[CameraEvent], None] | None = None,
        max_fps: float = MAX_FPS,
        max_failures: int = 3,
        retry_delay_s: float = 0.05,
    ) -> None:
        self.ctx = ctx
        self._factory = source_factory or ctx.open_camera
        self._on_frame = on_frame
        self._on_event = on_event
        self._min_interval = 1.0 / min(max(max_fps, 0.1), MAX_FPS)
        self._max_failures = max(1, max_failures)
        self._retry_delay = max(0.0, retry_delay_s)
        self.overlay = OverlayState()
        self._lock = threading.Lock()
        self._latest: np.ndarray | None = None
        self._thread: threading.Thread | None = None
        self._stop = threading.Event()

    # -- camera thread ----------------------------------------------------------------
    @property
    def running(self) -> bool:
        t = self._thread
        return t is not None and t.is_alive()

    def start(self) -> None:
        if self.running:
            return
        self._stop = threading.Event()
        key = self.camera_key
        self._thread = threading.Thread(
            target=self._run, args=(key, self._stop), name="kerf-camera", daemon=True
        )
        self._thread.start()

    def stop(self, timeout: float = 2.0) -> None:
        """Ask the thread to end and wait briefly; never blocks longer than ``timeout``."""
        self._stop.set()
        t = self._thread
        if t is not None and t is not threading.current_thread():
            t.join(timeout)
        self._thread = None

    def _emit(self, event: CameraEvent) -> None:
        if self._on_event is not None:
            try:
                self._on_event(event)
            except Exception:
                log.exception("camera event callback failed")

    def _run(self, key: str, stop: threading.Event) -> None:
        source: CameraSource | None = None
        try:
            source = self._factory(key)
            source.open()
        except Exception as exc:
            self._emit(CameraLost(f"cannot open camera: {exc}"))
            self._close(source)
            return
        self._emit(CameraOpened())
        fails = 0
        last_emit = 0.0
        try:
            while not stop.is_set():
                try:
                    raw = source.read()
                    frame = None if raw is None else check_frame(raw)
                except Exception:
                    frame = None
                if frame is None:
                    fails += 1
                    if fails >= self._max_failures:
                        self._emit(CameraLost("no frames from the camera"))
                        return
                    stop.wait(self._retry_delay)
                    continue
                fails = 0
                with self._lock:
                    self._latest = frame
                self.overlay.push(frame)
                now = time.monotonic()
                if now - last_emit >= self._min_interval:
                    last_emit = now
                    if self._on_frame is not None:
                        try:
                            self._on_frame(frame)
                        except Exception:
                            log.exception("camera frame callback failed")
                stop.wait(0.002)  # a source that never blocks must not spin the CPU
        finally:
            self._close(source)

    @staticmethod
    def _close(source: CameraSource | None) -> None:
        if source is not None:
            with contextlib.suppress(Exception):
                source.close()

    def latest_frame(self) -> np.ndarray | None:
        """A copy of the newest good frame, or ``None`` before the first one."""
        with self._lock:
            return None if self._latest is None else self._latest.copy()

    # -- identity ---------------------------------------------------------------------
    @property
    def camera_key(self) -> str:
        return self.ctx.prefs().camera_key or DEFAULT_CAMERA_KEY

    def set_camera_key(self, key: str) -> None:
        prefs = self.ctx.prefs()
        self.ctx.config.save_prefs(prefs.model_copy(update={"camera_key": key}))

    @property
    def setup_name(self) -> str:
        """The alignment slot for the active setup profile (flat, honeycomb, rotary)."""
        prefs = self.ctx.prefs()
        sp = self.ctx.machine_profile().setup_profiles.get(prefs.setup_profile)
        return sp.camera_alignment if sp is not None else prefs.setup_profile

    # -- persistence ------------------------------------------------------------------
    def _path(self, key: str | None = None) -> Path:
        return self.ctx.config.root / "cameras" / f"{_file_stem(key or self.camera_key)}.json"

    def calibration(self) -> CameraCalibration:
        """The stored calibration for the current camera (empty if none)."""
        key = self.camera_key
        path = self._path(key)
        if not path.exists():
            return CameraCalibration(camera_key=key)
        try:
            return CameraCalibration.model_validate_json(path.read_text(encoding="utf-8"))
        except (OSError, UnicodeDecodeError, ValidationError) as exc:
            raise ConfigError(f"{path.name}: cannot load camera calibration ({exc})") from exc

    def _save(self, cal: CameraCalibration) -> None:
        path = self._path(cal.camera_key)
        path.parent.mkdir(parents=True, exist_ok=True)
        atomic_write(path, (cal.model_dump_json(indent=2) + "\n").encode("utf-8"))

    def save_lens(self, lens: LensCalibration) -> None:
        """Store a lens; alignments made with an older lens are dropped (A21)."""
        self._save(CameraCalibration(camera_key=self.camera_key, lens=lens))

    def alignment(self, setup: str | None = None) -> BedAlignment | None:
        return self.calibration().alignments.get(setup or self.setup_name)

    # -- workflows --------------------------------------------------------------------
    def calibrate_lens(self, frames: Sequence[np.ndarray]) -> LensCalibration:
        lens = calibrate_lens(frames)
        self.save_lens(lens)
        return lens

    def solve_and_save(
        self,
        img_pts: Sequence[Pt],
        bed_pts: Sequence[Pt],
        *,
        frame_size: tuple[int, int] | None = None,
        setup: str | None = None,
    ) -> BedAlignment:
        """Solve pixels -> bed and store it under ``setup`` (default: the active setup profile)."""
        name = setup or self.setup_name
        cal = self.calibration()
        al = solve_alignment(img_pts, bed_pts, cal.lens, name, frame_size)
        self._save(cal.model_copy(update={"alignments": {**cal.alignments, name: al}}))
        return al

    def burn_targets(self, jobs: JobService, *, confirm_safety: bool = False) -> RunningJob:
        """Burn the alignment crosses. The only path is ``JobService.start`` (ack and preflight)."""
        doc = alignment_targets(jobs.machine)
        return jobs.start(doc, AssetStore(), JobOptions(), confirm_safety=confirm_safety)

    def expected_targets(self) -> list[Pt]:
        return target_points(self.ctx.machine_profile())
