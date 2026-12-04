"""Alignment targets: the burnable cross document and the detector that finds them in a frame."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from typing import Final

import cv2
import numpy as np

from kerf.core.document import CutSettings, Document, Layer, PathShape, Shape
from kerf.core.geometry import Pt
from kerf.core.machine import MachineProfile
from kerf.vision.source import check_frame

ARM_MM: Final[float] = 5.0
TARGET_LAYER: Final[str] = "targets"
_NS = uuid.UUID("6b3c1d3e-7a52-4c1b-9e5d-0f3a2f1c8b11")
MAX_EXPECTED: Final[int] = 64
MIN_BLOB_AREA: Final[int] = 12


def target_points(machine: MachineProfile, margin_mm: float = 30) -> list[Pt]:
    """The 3 x 3 cross centres in bed mm, raster order as a top-down camera sees them.

    Rows run from the back of the bed (large Y) to the front, columns left to right, so the
    list pairs with ``detect_crosses`` output for an upright camera.
    """
    if not 0 < margin_mm < min(machine.bed_w_mm, machine.bed_h_mm) / 2 - ARM_MM:
        raise ValueError("margin does not fit the bed")
    xs = (margin_mm, machine.bed_w_mm / 2, machine.bed_w_mm - margin_mm)
    ys = (machine.bed_h_mm - margin_mm, machine.bed_h_mm / 2, margin_mm)
    return [Pt(x, y) for y in ys for x in xs]


def alignment_targets(
    machine: MachineProfile,
    margin_mm: float = 30,
    *,
    speed_mm_min: float = 3000,
    power_pct: float = 15,
) -> Document:
    """A document of nine crosses at ``target_points`` (absolute bed coordinates)."""
    pts = target_points(machine, margin_mm)
    now = datetime.now(UTC)
    layer = Layer(
        id=TARGET_LAYER,
        name="Alignment targets",
        color="#e03c3c",
        mode="line",
        settings=CutSettings(speed_mm_min=speed_mm_min, power_max_pct=power_pct),
    )
    shapes: list[Shape] = [
        PathShape(
            id=uuid.uuid5(_NS, f"{machine.id}/{i}"),
            layer_id=TARGET_LAYER,
            d=(
                f"M {p.x - ARM_MM:g} {p.y:g} L {p.x + ARM_MM:g} {p.y:g} "
                f"M {p.x:g} {p.y - ARM_MM:g} L {p.x:g} {p.y + ARM_MM:g}"
            ),
        )
        for i, p in enumerate(pts)
    ]
    return Document(
        id=uuid.uuid5(_NS, f"{machine.id}/doc"),
        name="Alignment targets",
        shapes=shapes,
        layers=[layer],
        created_at=now,
        modified_at=now,
    )


def _raster_order(pts: list[tuple[float, float]]) -> list[tuple[float, float]]:
    """Rows top to bottom (a gap above a quarter of the height starts a row), then left to right."""
    pts = sorted(pts, key=lambda p: p[1])
    span = pts[-1][1] - pts[0][1]
    rows: list[list[tuple[float, float]]] = [[pts[0]]]
    for p in pts[1:]:
        if p[1] - rows[-1][-1][1] > max(span / 4.0, 3.0):
            rows.append([])
        rows[-1].append(p)
    return [p for row in rows for p in sorted(row)]


def detect_crosses(frame: np.ndarray, expected: int) -> list[Pt]:
    """Find dark cross marks on a lighter ground. Best effort: ``[]`` unless ``expected`` are found.

    The result is in raster order (top row first, left to right); the caller pairs it with
    ``target_points``. The GUI falls back to clicking when this returns an empty list.
    """
    if not 1 <= expected <= MAX_EXPECTED:
        raise ValueError("expected count out of range")
    img = check_frame(frame)
    gray = img if img.ndim == 2 else cv2.cvtColor(img, cv2.COLOR_BGR2GRAY)
    blur = cv2.GaussianBlur(gray, (0, 0), 1.0)
    lo, hi = int(blur.min()), int(blur.max())
    if hi - lo < 40:  # no contrast: blank or washed out
        return []
    thr, bw = cv2.threshold(blur, 0, 255, cv2.THRESH_BINARY_INV | cv2.THRESH_OTSU)
    n, _lab, stats, _cent = cv2.connectedComponentsWithStats(bw, connectivity=8)
    h_img, w_img = gray.shape
    cand: list[tuple[int, tuple[int, int, int, int]]] = []
    for i in range(1, n):
        x, y, w, h, area = (int(v) for v in stats[i])
        if area < MIN_BLOB_AREA or w < 4 or h < 4:
            continue
        if x == 0 or y == 0 or x + w >= w_img or y + h >= h_img:
            continue  # touching the frame edge: not a whole mark
        if not 0.6 <= w / h <= 1.67 or area / (w * h) > 0.7:
            continue
        cand.append((area, (x, y, w, h)))
    if len(cand) != expected:
        return []
    inv = (255.0 - gray.astype(np.float64)) - (255.0 - float(thr))
    out: list[tuple[float, float]] = []
    for _area, (x, y, w, h) in cand:
        pad = 3
        x0, y0 = max(x - pad, 0), max(y - pad, 0)
        x1, y1 = min(x + w + pad, w_img), min(y + h + pad, h_img)
        wgt = np.clip(inv[y0:y1, x0:x1], 0.0, None)
        s = float(wgt.sum())
        if s <= 0:
            return []
        ys, xs = np.mgrid[y0:y1, x0:x1]
        out.append((float((wgt * xs).sum() / s), float((wgt * ys).sum() / s)))
    return [Pt(x, y) for x, y in _raster_order(out)]
