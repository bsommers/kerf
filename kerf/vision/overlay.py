"""Overlay: warp a camera frame onto the bed, plus the Qt-free overlay state."""

from __future__ import annotations

import threading
from typing import Final, Literal

import cv2
import numpy as np

from kerf.core.camera import BedAlignment, LensCalibration
from kerf.core.geometry import Rect
from kerf.vision.lens import CalibrationError, lens_arrays
from kerf.vision.source import check_frame

MAX_OUT_SIDE: Final[int] = 4096
MAX_OUT_PIXELS: Final[int] = 12_000_000
OverlayMode = Literal["live", "snapshot"]


def warp_to_bed(
    frame: np.ndarray,
    lens: LensCalibration | None,
    align: BedAlignment,
    px_per_mm: float,
    bed: Rect,
) -> np.ndarray:
    """Top-down bed image of size ``(bed.height * px_per_mm, bed.width * px_per_mm)``.

    Row 0 is the back of the bed (largest Y), column 0 is ``bed.x0``. Output pixel (u, v) shows
    bed point ``(x0 + u / ppm, y1 - v / ppm)`` mm.
    """
    img = check_frame(frame)
    if not px_per_mm > 0 or not np.isfinite(px_per_mm):
        raise CalibrationError("px_per_mm must be positive")
    out_w, out_h = round(bed.width * px_per_mm), round(bed.height * px_per_mm)
    if (
        not 1 <= out_w <= MAX_OUT_SIDE
        or not 1 <= out_h <= MAX_OUT_SIDE
        or out_w * out_h > MAX_OUT_PIXELS
    ):
        raise CalibrationError("overlay output size is outside the supported range")
    src = img
    if lens is not None:
        if (img.shape[1], img.shape[0]) != (lens.image_w, lens.image_h):
            raise CalibrationError("frame size differs from the lens calibration; recalibrate")
        k, d = lens_arrays(lens)
        src = np.asarray(cv2.undistort(img, k, d, None, k), dtype=np.uint8)
    h = np.array(align.H, dtype=np.float64)
    try:
        h_inv = np.linalg.inv(h)
    except np.linalg.LinAlgError as exc:
        raise CalibrationError("alignment matrix is singular") from exc
    s = np.array([[1.0 / px_per_mm, 0.0, bed.x0], [0.0, -1.0 / px_per_mm, bed.y1], [0.0, 0.0, 1.0]])
    out = cv2.warpPerspective(
        src,
        h_inv @ s,
        (out_w, out_h),
        flags=cv2.INTER_LINEAR | cv2.WARP_INVERSE_MAP,
        borderMode=cv2.BORDER_CONSTANT,
        borderValue=0,
    )
    return np.asarray(out, dtype=np.uint8)


class OverlayState:
    """Thread-safe overlay model: keeps the last good frame so a lost camera never blanks it."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._live: np.ndarray | None = None
        self._snap: np.ndarray | None = None
        self.mode: OverlayMode = "live"
        self._opacity = 0.5

    @property
    def opacity(self) -> float:
        return self._opacity

    @opacity.setter
    def opacity(self, v: float) -> None:
        self._opacity = min(1.0, max(0.0, float(v))) if np.isfinite(v) else self._opacity

    def push(self, frame: np.ndarray | None) -> None:
        """A new live frame; ``None`` (a failed read) is ignored."""
        if frame is None:
            return
        with self._lock:
            self._live = frame

    def snapshot(self) -> bool:
        """Freeze the current live frame as the snapshot; ``False`` if there is none yet."""
        with self._lock:
            if self._live is None:
                return False
            self._snap = self._live.copy()
            return True

    def frame(self) -> np.ndarray | None:
        """The frame to show for the current mode (snapshot mode falls back to nothing)."""
        with self._lock:
            return self._snap if self.mode == "snapshot" else self._live

    def last_live(self) -> np.ndarray | None:
        with self._lock:
            return self._live
