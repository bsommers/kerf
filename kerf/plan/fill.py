"""Fill (raster-scan) planner: even-odd groups, union across groups, scanline moves."""

from __future__ import annotations

import math
from collections.abc import Sequence

import numpy as np
import pyclipper  # type: ignore[import-untyped]

from kerf.core.document import CutSettings
from kerf.core.geometry import Polyline
from kerf.plan.ir import Move, PlanWarning

_SCALE = 1000.0  # clipper integer grid: 1 um
_MIN_RUN = 1e-9  # runs shorter than this (mm) are dropped

Ring = list[tuple[float, float]]


def _ring(poly: Polyline) -> list[tuple[int, int]] | None:
    pts = [(round(p.x * _SCALE), round(p.y * _SCALE)) for p in poly.pts]
    if len(pts) > 1 and pts[0] == pts[-1]:
        pts.pop()
    return pts if len(pts) >= 3 and pyclipper.Area(pts) != 0 else None


def _region(groups: Sequence[Sequence[Polyline]], warnings: list[PlanWarning]) -> list[Ring]:
    """Even-odd within each group, then union of all groups; returns rings in mm."""
    parts: list[list[tuple[int, int]]] = []
    for group in groups:
        rings: list[list[tuple[int, int]]] = []
        for poly in group:
            if not poly.closed:
                warnings.append(
                    PlanWarning("OPEN_PATH_FILL", "open path on a fill layer was ignored", None)
                )
                continue
            r = _ring(poly)
            if r is not None:
                rings.append(r)
        if not rings:
            continue
        pc = pyclipper.Pyclipper()
        pc.AddPaths(rings, pyclipper.PT_SUBJECT, True)
        parts.extend(pc.Execute(pyclipper.CT_UNION, pyclipper.PFT_EVENODD, pyclipper.PFT_EVENODD))
    if not parts:
        return []
    pc = pyclipper.Pyclipper()
    pc.AddPaths(parts, pyclipper.PT_SUBJECT, True)
    merged = pc.Execute(pyclipper.CT_UNION, pyclipper.PFT_NONZERO, pyclipper.PFT_NONZERO)
    return [[(x / _SCALE, y / _SCALE) for x, y in r] for r in merged if len(r) >= 3]


def _cos_sin(angle_deg: float) -> tuple[float, float]:
    a = angle_deg % 360.0
    exact = {0.0: (1.0, 0.0), 90.0: (0.0, 1.0), 180.0: (-1.0, 0.0), 270.0: (0.0, -1.0)}
    if a in exact:
        return exact[a]
    r = math.radians(a)
    return math.cos(r), math.sin(r)


def _crossings(rings: list[Ring], interval: float) -> dict[int, list[float]]:
    """x of every edge crossing per scanline index k (y = k*interval), half-open [lo, hi)."""
    rows: dict[int, list[float]] = {}
    for ring in rings:
        n = len(ring)
        for i in range(n):
            xa, ya = ring[i]
            xb, yb = ring[(i + 1) % n]
            if ya == yb:
                continue
            lo, hi = (ya, yb) if ya < yb else (yb, ya)
            k0 = math.ceil(lo / interval) - 1
            k1 = math.ceil(hi / interval) + 1
            ks = np.arange(k0, k1 + 1)
            ys = ks * interval
            sel = (ys >= lo) & (ys < hi)
            ks, ys = ks[sel], ys[sel]
            if ks.size == 0:
                continue
            xs = xa + (xb - xa) * (ys - ya) / (yb - ya)
            for k, x in zip(ks.tolist(), xs.tolist(), strict=True):
                rows.setdefault(k, []).append(x)
    return rows


def plan_fill(
    groups: Sequence[Sequence[Polyline]], st: CutSettings
) -> tuple[list[Move], list[PlanWarning]]:
    """Plan raster-fill moves for shape groups. Returns (moves, warnings).

    Passes are not expanded here. Power is ``power_max_pct``; every burn and S0 lead/gap move
    carries the layer feed so speed is constant, and travel between scanlines is a rapid.
    """
    warnings: list[PlanWarning] = []
    region = _region(groups, warnings)
    if not region:
        return [], warnings
    c, s = _cos_sin(st.angle_deg)
    rotated = [[(x * c + y * s, -x * s + y * c) for x, y in r] for r in region]
    interval = st.line_interval_mm
    ov = st.overscan_mm
    power = st.power_max_pct / 100.0
    feed = st.speed_mm_min
    rows = _crossings(rotated, interval)

    moves: list[Move] = []

    def emit(x: float, y: float, p: float, f: float | None) -> None:
        moves.append(Move(x * c - y * s, x * s + y * c, p, f))

    n_row = 0
    for k in sorted(rows):
        xs = sorted(rows[k])
        it = iter(xs)  # consecutive crossing pairs (even-odd)
        runs = [(a, b) for a, b in zip(it, it, strict=False) if b - a > _MIN_RUN]
        if not runs:
            continue
        y = k * interval
        reverse = st.bidirectional and n_row % 2 == 1
        n_row += 1
        if reverse:
            runs = [(b, a) for a, b in reversed(runs)]
        d = -1.0 if reverse else 1.0
        emit(runs[0][0] - d * ov, y, 0.0, None)
        if ov > 0:
            emit(runs[0][0], y, 0.0, feed)
        for i, (_a, b) in enumerate(runs):
            emit(b, y, power, feed)
            if i + 1 == len(runs):
                break
            na = runs[i + 1][0]
            gap = abs(na - b)
            if gap <= 2 * ov:
                emit(na, y, 0.0, feed)
            else:
                if ov > 0:
                    emit(b + d * ov, y, 0.0, feed)
                emit(na - d * ov, y, 0.0, None)
                if ov > 0:
                    emit(na, y, 0.0, feed)
        if ov > 0:
            emit(runs[-1][1] + d * ov, y, 0.0, feed)
    return moves, warnings
