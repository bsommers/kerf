"""Convert document shapes to machine-frame polylines (shape.transform applied)."""

from __future__ import annotations

import math

from kerf.core.document import (
    EllipseShape,
    PathShape,
    PolygonShape,
    RectShape,
    Shape,
    TextShape,
)
from kerf.core.geometry import Polyline, Pt, apply, flatten_path


def _arc_steps(radius: float, sweep: float, tol_mm: float) -> int:
    """Segments needed so the chord sagitta stays within ``tol_mm``."""
    if radius <= tol_mm:
        return max(1, math.ceil(abs(sweep) / (math.pi / 2)))
    step = 2.0 * math.acos(1.0 - tol_mm / radius)
    return max(1, math.ceil(abs(sweep) / step))


def _rect(w: float, h: float, r: float, tol_mm: float) -> list[Pt]:
    r = min(r, w / 2.0, h / 2.0)
    if r <= 0.0:
        return [Pt(0.0, 0.0), Pt(w, 0.0), Pt(w, h), Pt(0.0, h)]
    n = _arc_steps(r, math.pi / 2, tol_mm)
    pts: list[Pt] = []
    # corner centre and start angle, walking counter-clockwise from bottom-right
    for cx, cy, a0 in ((w - r, r, -90.0), (w - r, h - r, 0.0), (r, h - r, 90.0), (r, r, 180.0)):
        for i in range(n + 1):
            a = math.radians(a0 + 90.0 * i / n)
            pts.append(Pt(cx + r * math.cos(a), cy + r * math.sin(a)))
    return pts


def _ellipse(rx: float, ry: float, tol_mm: float) -> list[Pt]:
    n = _arc_steps(max(rx, ry), 2.0 * math.pi, tol_mm)
    n = max(16, 4 * math.ceil(n / 4))  # multiple of 4: extremes land on vertices
    return [
        Pt(rx * math.cos(2.0 * math.pi * i / n), ry * math.sin(2.0 * math.pi * i / n))
        for i in range(n)
    ]


def _polygon(sides: int, radius: float, ratio: float | None) -> list[Pt]:
    count = sides * 2 if ratio is not None else sides
    pts: list[Pt] = []
    for i in range(count):
        rad = radius if ratio is None or i % 2 == 0 else radius * ratio
        a = -math.pi / 2.0 + 2.0 * math.pi * i / count
        pts.append(Pt(rad * math.cos(a), rad * math.sin(a)))
    return pts


def shape_to_polylines(s: Shape, tol_mm: float = 0.01) -> list[Polyline]:
    """Flatten ``s`` to polylines in the machine frame. Images yield no vectors."""
    local: list[Polyline]
    if isinstance(s, RectShape):
        local = [Polyline(tuple(_rect(s.w, s.h, s.corner_radius, tol_mm)), True)]
    elif isinstance(s, EllipseShape):
        local = [Polyline(tuple(_ellipse(s.rx, s.ry, tol_mm)), True)]
    elif isinstance(s, PolygonShape):
        local = [Polyline(tuple(_polygon(s.sides, s.radius, s.star_inner_ratio)), True)]
    elif isinstance(s, PathShape):
        local = flatten_path(s.d, tol_mm)
    elif isinstance(s, TextShape):
        local = flatten_path(s.outline_d, tol_mm)
    else:
        return []
    t = s.transform
    return [Polyline(tuple(apply(t, p) for p in poly.pts), poly.closed) for poly in local]
