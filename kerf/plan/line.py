"""Line (vector cut) planner: kerf offset, inner-first ordering, nearest-neighbour."""

from __future__ import annotations

import math

import pyclipper  # type: ignore[import-untyped]

from kerf.core.document import CutSettings
from kerf.core.geometry import Polyline, Pt
from kerf.plan.ir import Move, PlanWarning

_SCALE = 1000.0  # clipper integer grid: 1 um
_MITER_LIMIT = 2.0
_EPS = 1e-9


def _norm(poly: Polyline) -> Polyline:
    """Drop an explicit closing point on closed polylines."""
    pts = poly.pts
    if poly.closed and len(pts) > 1 and pts[0] == pts[-1]:
        pts = pts[:-1]
    return Polyline(pts, poly.closed)


def _inside(pt: Pt, ring: tuple[Pt, ...]) -> bool:
    inside = False
    j = len(ring) - 1
    for i, a in enumerate(ring):
        b = ring[j]
        if (a.y > pt.y) != (b.y > pt.y):
            xc = (b.x - a.x) * (pt.y - a.y) / (b.y - a.y) + a.x
            if pt.x < xc:
                inside = not inside
        j = i
    return inside


def _bbox(pts: tuple[Pt, ...]) -> tuple[float, float, float, float]:
    xs = [p.x for p in pts]
    ys = [p.y for p in pts]
    return min(xs), min(ys), max(xs), max(ys)


def _contained_in(polys: list[Polyline]) -> list[set[int]]:
    """For each polyline, the indices of closed polylines that contain it."""
    boxes = [_bbox(p.pts) if p.pts else (0.0, 0.0, 0.0, 0.0) for p in polys]
    out: list[set[int]] = [set() for _ in polys]
    for i, a in enumerate(polys):
        if not a.pts:
            continue
        for j, b in enumerate(polys):
            if i == j or not b.closed or len(b.pts) < 3:
                continue
            ba, bb = boxes[i], boxes[j]
            if not (bb[0] <= ba[0] and bb[1] <= ba[1] and ba[2] <= bb[2] and ba[3] <= bb[3]):
                continue
            if ba == bb and a.closed:
                continue  # identical extents: not nested
            votes = sum(_inside(p, b.pts) for p in a.pts)
            if votes * 2 > len(a.pts):
                out[i].add(j)
    return out


def _offset(polys: list[Polyline], delta: float, warnings: list[PlanWarning]) -> list[Polyline]:
    """Kerf-offset closed paths (+ = grow material, holes move the other way)."""
    if delta == 0.0:
        return polys
    holes_of = _contained_in(polys)
    out: list[Polyline] = []
    for i, poly in enumerate(polys):
        if not poly.closed or len(poly.pts) < 3:
            out.append(poly)
            continue
        depth = sum(1 for j in holes_of[i] if polys[j].closed)
        d = delta if depth % 2 == 0 else -delta
        co = pyclipper.PyclipperOffset(_MITER_LIMIT, 0.25)
        co.AddPath(
            [(round(p.x * _SCALE), round(p.y * _SCALE)) for p in poly.pts],
            pyclipper.JT_MITER,
            pyclipper.ET_CLOSEDPOLYGON,
        )
        result = co.Execute(d * _SCALE)
        rings = [r for r in result if len(r) >= 3]
        if not rings:
            warnings.append(
                PlanWarning(
                    "TINY_SEGMENT",
                    f"shape collapsed under kerf offset {delta:+g} mm and was skipped",
                    None,
                )
            )
            continue
        for r in rings:
            out.append(Polyline(tuple(Pt(x / _SCALE, y / _SCALE) for x, y in r), True))
    return out


def _dist(a: Pt, b: Pt) -> float:
    return math.hypot(a.x - b.x, a.y - b.y)


def _start_cost(poly: Polyline, pos: Pt) -> tuple[float, int, bool]:
    """Best (distance, start index, reversed) for entering ``poly`` from ``pos``."""
    pts = poly.pts
    if poly.closed:
        best = min(range(len(pts)), key=lambda k: _dist(pos, pts[k]))
        return _dist(pos, pts[best]), best, False
    d0, d1 = _dist(pos, pts[0]), _dist(pos, pts[-1])
    return (d0, 0, False) if d0 <= d1 else (d1, len(pts) - 1, True)


def _oriented(poly: Polyline, start: int, rev: bool) -> list[Pt]:
    pts = list(poly.pts)
    if poly.closed:
        return pts[start:] + pts[:start] + [pts[start]]
    return pts[::-1] if rev else pts


def _travel(seq: list[list[Pt]]) -> float:
    pos = Pt(0.0, 0.0)
    total = 0.0
    for path in seq:
        total += _dist(pos, path[0])
        pos = path[-1]
    return total


def _order(polys: list[Polyline], inner_first: bool, optimize: bool) -> list[list[Pt]]:
    n = len(polys)
    inside = _contained_in(polys) if inner_first else [set() for _ in polys]
    # pending[j] = indices that must be cut before j (everything nested in j)
    must_precede: list[set[int]] = [set() for _ in range(n)]
    for i, outers in enumerate(inside):
        for j in outers:
            must_precede[j].add(i)
    depth = [len(s) for s in inside]
    baseline_idx = sorted(range(n), key=lambda i: -depth[i]) if inner_first else list(range(n))
    baseline = [_oriented(polys[i], 0, False) for i in baseline_idx]
    if not optimize:
        return baseline

    done: set[int] = set()
    pos = Pt(0.0, 0.0)
    nn: list[list[Pt]] = []
    while len(done) < n:
        best: tuple[float, int, int, bool] | None = None
        for i in range(n):
            if i in done or not must_precede[i] <= done:
                continue
            d, s, r = _start_cost(polys[i], pos)
            if best is None or d < best[0] - _EPS:
                best = (d, i, s, r)
        assert best is not None  # containment is acyclic, so a candidate always exists
        _, i, s, r = best
        path = _oriented(polys[i], s, r)
        nn.append(path)
        done.add(i)
        pos = path[-1]
    return nn if _travel(nn) <= _travel(baseline) else baseline


def plan_line(
    polys: list[Polyline],
    st: CutSettings,
    inner_first: bool,
    optimize: bool,
) -> tuple[list[Move], list[PlanWarning]]:
    """Plan vector cutting moves. Returns (moves, warnings).

    Deviation from the plan sketch: warnings are returned alongside the moves.
    """
    warnings: list[PlanWarning] = []
    work = [_norm(p) for p in polys]
    work = [p for p in work if len(p.pts) >= (3 if p.closed else 2)]
    work = _offset(work, st.kerf_offset_mm, warnings)
    if not work:
        return [], warnings
    paths = _order(work, inner_first, optimize)
    power = st.power_max_pct / 100.0
    once: list[Move] = []
    for path in paths:
        once.append(Move(path[0].x, path[0].y, 0.0, None))
        once.extend(Move(p.x, p.y, power, st.speed_mm_min) for p in path[1:])
    return once * st.passes, warnings
