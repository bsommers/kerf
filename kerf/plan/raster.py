"""Raster (image layer) planner: resample, dither, and lazy per-row burn runs (A12, A13, A18)."""

from __future__ import annotations

from collections.abc import Iterator

import numpy as np
import numpy.typing as npt
from PIL import Image

from kerf.core.document import CutSettings
from kerf.core.geometry import Affine
from kerf.plan.ir import RasterRow, RasterRows

ByteArray = npt.NDArray[np.uint8]
BoolArray = npt.NDArray[np.bool_]

# Jarvis-Judice-Ninke kernel as (row offset, column offset, weight/48).
_JJN = (
    (0, 1, 7),
    (0, 2, 5),
    (1, -2, 3),
    (1, -1, 5),
    (1, 0, 7),
    (1, 1, 5),
    (1, 2, 3),
    (2, -2, 1),
    (2, -1, 3),
    (2, 0, 5),
    (2, 1, 3),
    (2, 2, 1),
)


def _grid(w_mm: float, h_mm: float, interval: float) -> tuple[int, int]:
    """Pixel counts (nx, ny) so that the pixel pitch is ``interval`` on both axes."""
    return max(1, round(w_mm / interval)), max(1, round(h_mm / interval))


def _resample(img: ByteArray, nx: int, ny: int) -> ByteArray:
    if img.shape == (ny, nx):
        return img
    out = Image.fromarray(img, "L").resize((nx, ny), Image.Resampling.BOX)
    return np.asarray(out, dtype=np.uint8)


def _jarvis(gray: ByteArray) -> BoolArray:
    """Jarvis error diffusion; True = burn (dark).

    Error diffusion is serial along a row, so a plain row-wise numpy kernel is impossible.
    Instead pixels are processed along wavefronts ``t = col + 3*row``: every pixel on a
    wavefront depends only on earlier wavefronts, so each wavefront is one vectorised step.
    """
    h, w = gray.shape
    buf = np.zeros((h + 2, w + 4), dtype=np.float64)
    buf[:h, 2 : w + 2] = gray
    out = np.zeros((h, w), dtype=np.bool_)
    for t in range(w + 3 * (h - 1)):
        r0 = max(0, -((w - 1 - t) // 3))  # ceil((t - (w - 1)) / 3)
        r1 = min(h - 1, t // 3)
        if r0 > r1:
            continue
        r = np.arange(r0, r1 + 1)
        c = t - 3 * r
        old = buf[r, c + 2]
        white = old >= 128.0
        err = old - np.where(white, 255.0, 0.0)
        out[r, c] = ~white
        for dr, dc, wt in _JJN:
            buf[r + dr, c + dc + 2] += err * (wt / 48.0)
    return out


def _levels(gray: ByteArray, st: CutSettings) -> ByteArray:
    """Compact per-pixel levels: 0 = no burn; see ``_power_lut`` for the level -> power map."""
    if st.dither == "grayscale":
        return np.asarray(255 - gray, dtype=np.uint8)
    if st.dither == "threshold":
        burn = gray < st.threshold
    elif st.dither == "floyd_steinberg":
        burn = ~np.asarray(Image.fromarray(gray, "L").convert("1"), dtype=np.bool_)
    else:
        burn = _jarvis(gray)
    return burn.astype(np.uint8)


def _power_lut(st: CutSettings) -> npt.NDArray[np.float64]:
    lo, hi = st.power_min_pct / 100.0, st.power_max_pct / 100.0
    if st.dither == "grayscale":
        lut = lo + (hi - lo) * (np.arange(256, dtype=np.float64) / 255.0)
        lut[0] = 0.0
        return lut
    lut = np.zeros(256, dtype=np.float64)
    lut[1:] = hi
    return lut


def _prepared(img: ByteArray, w_mm: float, h_mm: float, st: CutSettings) -> ByteArray:
    nx, ny = _grid(w_mm, h_mm, st.line_interval_mm)
    gray = _resample(np.asarray(img, dtype=np.uint8), nx, ny)
    if st.negative:
        gray = np.asarray(255 - gray, dtype=np.uint8)
    return gray


def dither_bitmap(img: ByteArray, w_mm: float, h_mm: float, st: CutSettings) -> BoolArray:
    """Resampled, dithered burn bitmap (True = burn). Grayscale mode: True where v < 255."""
    return _levels(_prepared(img, w_mm, h_mm, st), st) > 0


def plan_raster(
    img: ByteArray, placement: Affine, w_mm: float, h_mm: float, st: CutSettings
) -> RasterRows:
    """Plan an image layer. Rows are in local mm (row 0 at the top, y = h - (i + 0.5) * interval);
    ``placement`` becomes ``RasterRows.transform``. Dithering happens once, up front, into a
    compact uint8 level array; per-row run arrays are built lazily on each iteration.

    Speed note: Jarvis is the slow mode (vectorised along wavefronts, but ~12 scatter updates
    per wavefront); Floyd-Steinberg uses Pillow's C code.
    """
    iv = st.line_interval_mm
    levels = _levels(_prepared(img, w_mm, h_mm, st), st)
    lut = _power_lut(st)
    ny, nx = levels.shape
    has_burn = levels.any(axis=1)
    min_len = iv * (1.0 - 1e-9)

    def rows() -> Iterator[RasterRow]:
        emitted = 0
        for i in range(ny):
            if not has_burn[i]:
                continue
            lv = levels[i]
            edges = np.concatenate(([0], np.flatnonzero(lv[1:] != lv[:-1]) + 1, [nx]))
            starts, ends = edges[:-1], edges[1:]
            x0 = starts * iv
            x1 = np.minimum(ends * iv, w_mm)
            keep = (lv[starts] > 0) & ((x1 - x0) >= min_len)
            if not keep.any():
                continue
            reverse = st.bidirectional and emitted % 2 == 1
            emitted += 1
            yield RasterRow(
                y=h_mm - (i + 0.5) * iv,
                x0=x0[keep],
                x1=x1[keep],
                power=lut[lv[starts][keep]],
                reverse=reverse,
            )

    return RasterRows(rows, st.speed_mm_min, st.overscan_mm, placement)
