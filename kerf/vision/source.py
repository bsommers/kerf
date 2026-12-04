"""Camera sources. ``CameraSource`` is the seam: tests use ``FileCamera`` or a fake."""

from __future__ import annotations

from collections.abc import Sequence
from pathlib import Path
from typing import Final, Protocol

import cv2
import numpy as np

from kerf.core.errors import KerfError

MAX_FRAME_PIXELS: Final[int] = 16_000_000
MAX_FRAME_SIDE: Final[int] = 8192
MAX_FILE_BYTES: Final[int] = 64 * 1024 * 1024


class CameraError(KerfError):
    """A camera frame is invalid or a camera could not be opened."""


class CameraSource(Protocol):
    def open(self) -> None: ...

    def read(self) -> np.ndarray | None:
        """The next frame, or ``None`` when there is none (the caller decides if it is lost)."""
        ...

    def close(self) -> None: ...


def check_frame(frame: object) -> np.ndarray:
    """Validate an untrusted frame: uint8, 2-D gray or 3-channel, bounded size."""
    if not isinstance(frame, np.ndarray):
        raise CameraError("frame is not an array")
    if frame.dtype != np.uint8 or frame.ndim not in (2, 3):
        raise CameraError("frame must be a uint8 gray or BGR image")
    if frame.ndim == 3 and frame.shape[2] != 3:
        raise CameraError("frame must have 1 or 3 channels")
    h, w = int(frame.shape[0]), int(frame.shape[1])
    if h < 1 or w < 1 or h > MAX_FRAME_SIDE or w > MAX_FRAME_SIDE or h * w > MAX_FRAME_PIXELS:
        raise CameraError(f"frame size {w}x{h} is outside the supported range")
    return frame


class OpenCVCamera:
    """A capture device through OpenCV. Never constructed by tests."""

    def __init__(self, index: int, width: int | None = None, height: int | None = None) -> None:
        if not 0 <= index <= 64:
            raise ValueError("camera index out of range")
        for v in (width, height):
            if v is not None and not 1 <= v <= MAX_FRAME_SIDE:
                raise ValueError("camera size out of range")
        self.index, self.width, self.height = index, width, height
        self._cap: cv2.VideoCapture | None = None

    def open(self) -> None:
        cap = cv2.VideoCapture(self.index)
        if not cap.isOpened():
            cap.release()
            raise CameraError(f"cannot open camera {self.index}")
        if self.width is not None:
            cap.set(cv2.CAP_PROP_FRAME_WIDTH, float(self.width))
        if self.height is not None:
            cap.set(cv2.CAP_PROP_FRAME_HEIGHT, float(self.height))
        self._cap = cap

    def read(self) -> np.ndarray | None:
        if self._cap is None:
            return None
        ok, frame = self._cap.read()
        return frame if ok else None

    def close(self) -> None:
        if self._cap is not None:
            self._cap.release()
            self._cap = None


class FileCamera:
    """Plays still images in order (tests, offline); ``None`` after the last unless looping."""

    def __init__(self, paths: Sequence[Path], loop: bool = False) -> None:
        self.paths = [Path(p) for p in paths]
        self.loop = loop
        self._i = 0
        self._open = False

    def open(self) -> None:
        if not self.paths:
            raise CameraError("no image files")
        self._i = 0
        self._open = True

    def read(self) -> np.ndarray | None:
        if not self._open:
            return None
        if self._i >= len(self.paths):
            if not self.loop:
                return None
            self._i = 0
        path = self.paths[self._i]
        self._i += 1
        try:
            if path.stat().st_size > MAX_FILE_BYTES:
                return None
            img = cv2.imread(str(path), cv2.IMREAD_UNCHANGED)
        except OSError:
            return None
        if img is None:
            return None
        return check_frame(img)

    def close(self) -> None:
        self._open = False


def parse_camera_key(key: str) -> tuple[str, int, str]:
    """Split ``"<backend>:<index>:<name>"``; raises ``CameraError`` if malformed."""
    parts = key.split(":", 2)
    if len(parts) != 3 or not parts[1].isdigit():
        raise CameraError(f"invalid camera key {key!r}")
    return parts[0], int(parts[1]), parts[2]


def open_camera(key: str) -> CameraSource:
    """The default source factory: an OpenCV device named by the camera key."""
    backend, index, _name = parse_camera_key(key)
    if backend != "opencv":
        raise CameraError(f"unsupported camera backend {backend!r}")
    return OpenCVCamera(index)
