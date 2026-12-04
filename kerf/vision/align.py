"""Bed alignment: RANSAC homography from undistorted pixels to bed mm (research D8, A21)."""

from __future__ import annotations

from collections.abc import Sequence
from datetime import UTC, datetime
from typing import Final

import cv2
import numpy as np

from kerf.core.camera import BedAlignment, LensCalibration
from kerf.core.geometry import Pt
from kerf.vision.lens import CalibrationError, undistort_points

MIN_PAIRS: Final[int] = 4
RANSAC_MIN_PAIRS: Final[int] = 6
MAX_PAIRS: Final[int] = 64
INLIER_MM: Final[float] = 1.0
WARN_RESIDUAL_MM: Final[float] = 1.0
MAX_RESIDUAL_MM: Final[float] = 2.0


def _fit(src: np.ndarray, dst: np.ndarray) -> np.ndarray | None:
    h, _ = cv2.findHomography(src, dst, 0)
    if h is None or not np.isfinite(h).all():
        return None
    return np.asarray(h, dtype=np.float64)


def apply_h(h: np.ndarray, pts: np.ndarray) -> np.ndarray:
    """Apply a 3x3 homography to (N, 2) points."""
    p = np.hstack([pts, np.ones((len(pts), 1))]) @ h.T
    w = p[:, 2:3]
    w = np.where(np.abs(w) < 1e-12, 1e-12, w)
    return np.asarray(p[:, :2] / w, dtype=np.float64)


def _ransac_inliers(src: np.ndarray, dst: np.ndarray) -> np.ndarray:
    h, mask = cv2.findHomography(src, dst, cv2.RANSAC, INLIER_MM, maxIters=2000, confidence=0.995)
    if h is None or mask is None:
        raise CalibrationError("could not fit a homography to the points")
    return np.asarray(mask, dtype=bool).ravel()


def _loo_rms(src: np.ndarray, dst: np.ndarray) -> float:
    """Leave-one-out RMS (mm); with too few points for it, the in-sample RMS."""
    n = len(src)
    errs: list[float] = []
    if n > MIN_PAIRS:
        for i in range(n):
            keep = np.arange(n) != i
            h = _fit(src[keep], dst[keep])
            if h is None:
                raise CalibrationError("degenerate point layout (collinear points?)")
            errs.append(float(np.linalg.norm(apply_h(h, src[i : i + 1])[0] - dst[i])))
    else:
        h = _fit(src, dst)
        if h is None:
            raise CalibrationError("degenerate point layout (collinear points?)")
        errs = [float(np.linalg.norm(a - b)) for a, b in zip(apply_h(h, src), dst, strict=True)]
    return float(np.sqrt(np.mean(np.square(errs))))


def solve_alignment(
    img_pts: Sequence[Pt],
    bed_pts: Sequence[Pt],
    lens: LensCalibration | None,
    setup: str,
    frame_size: tuple[int, int] | None = None,
) -> BedAlignment:
    """Solve pixels -> bed mm; ``CalibrationError`` on too few or bad points or residual > 2 mm.

    Points are raw image pixels; they are undistorted with ``lens`` first (A21). With six or more
    pairs a RANSAC pass drops outliers; the residual is the leave-one-out RMS over the inliers.
    """
    if len(img_pts) != len(bed_pts):
        raise CalibrationError("image and bed point lists differ in length")
    if len(img_pts) < MIN_PAIRS:
        raise CalibrationError(f"need at least {MIN_PAIRS} point pairs, got {len(img_pts)}")
    if len(img_pts) > MAX_PAIRS:
        raise CalibrationError(f"too many point pairs (max {MAX_PAIRS})")
    if lens is not None and frame_size is not None and frame_size != (lens.image_w, lens.image_h):
        raise CalibrationError(
            f"frame size {frame_size} differs from the lens calibration "
            f"({lens.image_w}x{lens.image_h}); recalibrate the lens"
        )
    raw = np.array([[p.x, p.y] for p in img_pts], dtype=np.float64)
    bed = np.array([[p.x, p.y] for p in bed_pts], dtype=np.float64)
    if not (np.isfinite(raw).all() and np.isfinite(bed).all()):
        raise CalibrationError("non-finite point coordinates")
    src = undistort_points(raw, lens)
    keep = np.ones(len(src), dtype=bool)
    if len(src) >= RANSAC_MIN_PAIRS:
        keep = _ransac_inliers(src, bed)
        if int(keep.sum()) < len(src) - max(1, len(src) // 4):
            raise CalibrationError("too few consistent points; check the target positions")
    h = _fit(src[keep], bed[keep])
    if h is None:
        raise CalibrationError("degenerate point layout (collinear points?)")
    residual = _loo_rms(src[keep], bed[keep])
    if residual > MAX_RESIDUAL_MM:
        raise CalibrationError(
            f"alignment residual {residual:.2f} mm exceeds {MAX_RESIDUAL_MM} mm; retry"
        )
    return BedAlignment(
        setup_profile=setup,
        H=h.tolist(),
        residual_mm=residual,
        created_at=datetime.now(UTC),
    )
