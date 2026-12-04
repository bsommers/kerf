"""Lens calibration from chessboard views (research D8)."""

from __future__ import annotations

from collections.abc import Sequence
from typing import Final

import cv2
import numpy as np

from kerf.core.camera import LensCalibration
from kerf.core.errors import KerfError
from kerf.vision.source import check_frame

MIN_FRAMES: Final[int] = 10
MAX_FRAMES: Final[int] = 60
MAX_RMS_PX: Final[float] = 1.0
MAX_BOARD_SIDE: Final[int] = 30


class CalibrationError(KerfError):
    """Calibration or alignment could not produce a trustworthy result."""


def _to_gray(frame: np.ndarray) -> np.ndarray:
    f = check_frame(frame)
    return f if f.ndim == 2 else cv2.cvtColor(f, cv2.COLOR_BGR2GRAY)


def find_board(frame: np.ndarray, board: tuple[int, int] = (9, 6)) -> np.ndarray | None:
    """Sub-pixel inner-corner positions (N, 2) float32 for a chessboard view, or ``None``."""
    gray = _to_gray(frame)
    flags = cv2.CALIB_CB_ADAPTIVE_THRESH | cv2.CALIB_CB_NORMALIZE_IMAGE
    ok, corners = cv2.findChessboardCorners(gray, board, None, flags)
    if not ok or corners is None:
        return None
    crit = (cv2.TERM_CRITERIA_EPS | cv2.TERM_CRITERIA_MAX_ITER, 40, 0.001)
    refined = cv2.cornerSubPix(gray, corners, (5, 5), (-1, -1), crit)
    return np.asarray(refined, dtype=np.float32).reshape(-1, 2)


def lens_arrays(lens: LensCalibration) -> tuple[np.ndarray, np.ndarray]:
    """``(K, dist)`` as float64 arrays."""
    return np.array(lens.K, dtype=np.float64), np.array(lens.dist, dtype=np.float64).reshape(-1, 1)


def undistort_points(pts: np.ndarray, lens: LensCalibration | None) -> np.ndarray:
    """Pixel points (N, 2) -> undistorted pixel points (same K), A21. ``None`` lens = identity."""
    arr = np.asarray(pts, dtype=np.float64).reshape(-1, 1, 2)
    if lens is None:
        return arr.reshape(-1, 2)
    k, d = lens_arrays(lens)
    out = cv2.undistortPoints(arr, k, d, P=k)
    return np.asarray(out, dtype=np.float64).reshape(-1, 2)


def calibrate_lens(
    frames: Sequence[np.ndarray],
    board: tuple[int, int] = (9, 6),
    square_mm: float = 25,
) -> LensCalibration:
    """Calibrate from chessboard views; ``CalibrationError`` if <10 usable frames or rms > 1 px."""
    cols, rows = board
    if not (2 <= cols <= MAX_BOARD_SIDE and 2 <= rows <= MAX_BOARD_SIDE) or not square_mm > 0:
        raise CalibrationError("invalid board geometry")
    if len(frames) > MAX_FRAMES:
        frames = frames[:MAX_FRAMES]
    obj = np.zeros((cols * rows, 3), np.float32)
    obj[:, :2] = np.mgrid[0:cols, 0:rows].T.reshape(-1, 2) * np.float32(square_mm)
    size: tuple[int, int] | None = None
    obj_pts: list[np.ndarray] = []
    img_pts: list[np.ndarray] = []
    for fr in frames:
        try:
            gray = _to_gray(fr)
        except KerfError:
            continue
        fsize = (int(gray.shape[1]), int(gray.shape[0]))
        if size is None:
            size = fsize
        elif fsize != size:
            continue
        corners = find_board(gray, board)
        if corners is not None:
            obj_pts.append(obj)
            img_pts.append(corners.reshape(-1, 1, 2))
    if size is None or len(img_pts) < MIN_FRAMES:
        raise CalibrationError(
            f"need at least {MIN_FRAMES} usable chessboard views, found {len(img_pts)}"
        )
    try:
        rms, k, dist, _r, _t = cv2.calibrateCamera(obj_pts, img_pts, size, None, None)
    except cv2.error as exc:
        raise CalibrationError(f"calibration failed: {exc}") from exc
    kk = np.asarray(k, dtype=np.float64)
    dd = np.asarray(dist, dtype=np.float64).ravel()
    if not (np.isfinite(rms) and np.isfinite(kk).all() and np.isfinite(dd).all()):
        raise CalibrationError("calibration produced non-finite values")
    if rms > MAX_RMS_PX:
        raise CalibrationError(f"calibration rms {rms:.2f} px exceeds {MAX_RMS_PX} px")
    return LensCalibration(
        image_w=size[0],
        image_h=size[1],
        K=kk.tolist(),
        dist=dd.tolist(),
        rms_px=float(rms),
    )
