"""Unit tests for the fill planner (F-01..F-05)."""

from __future__ import annotations

import math
import time

import pytest

from kerf.core.document import CutSettings
from kerf.core.geometry import Polyline, Pt
from kerf.plan.fill import plan_fill
from kerf.plan.ir import Move

Seg = tuple[float, float, float, float]


def _rect(x0: float, y0: float, x1: float, y1: float) -> Polyline:
    return Polyline((Pt(x0, y0), Pt(x1, y0), Pt(x1, y1), Pt(x0, y1)), True)


def _poly(*pts: tuple[float, float]) -> Polyline:
    return Polyline(tuple(Pt(x, y) for x, y in pts), True)


def _st(**kw: float | int | bool) -> CutSettings:
    base: dict[str, float | int | bool] = {
        "speed_mm_min": 1000.0,
        "power_max_pct": 50.0,
        "line_interval_mm": 1.0,
        "overscan_mm": 0.0,
    }
    base.update(kw)
    return CutSettings.model_validate(base)


def _burns(moves: list[Move]) -> list[Seg]:
    """Burn segments (x0, y0, x1, y1): moves with power > 0, from the previous position."""
    out: list[Seg] = []
    px = py = 0.0
    for m in moves:
        if m.power > 0:
            out.append((px, py, m.x, m.y))
        px, py = m.x, m.y
    return out


def _inside_even_odd(x: float, y: float, rings: list[Polyline]) -> bool:
    inside = False
    for r in rings:
        j = len(r.pts) - 1
        for i, a in enumerate(r.pts):
            b = r.pts[j]
            if (a.y > y) != (b.y > y) and x < (b.x - a.x) * (y - a.y) / (b.y - a.y) + a.x:
                inside = not inside
            j = i
    return inside


@pytest.mark.case("F-01")
def test_square_ten_lines_alternating() -> None:
    moves, warns = plan_fill([[_rect(0, 0, 10, 10)]], _st())
    assert warns == []
    burns = _burns(moves)
    assert len(burns) == 10
    assert [b[1] for b in burns] == [float(k) for k in range(10)]
    for k, b in enumerate(burns):
        assert b[3] == b[1]
        assert (b[0], b[2]) == ((0.0, 10.0) if k % 2 == 0 else (10.0, 0.0))
    assert all(m.power == 0.5 and m.feed == 1000.0 for m in moves if m.power > 0)


@pytest.mark.case("F-01")
def test_unidirectional_and_overscan_constant_feed() -> None:
    moves, _ = plan_fill([[_rect(0, 0, 10, 3)]], _st(bidirectional=False, overscan_mm=2.0))
    rapids = [m for m in moves if m.feed is None]
    assert all(m.power == 0 for m in rapids)
    assert [(m.x, m.y) for m in rapids] == [(-2.0, 0.0), (-2.0, 1.0), (-2.0, 2.0)]
    g1 = [m for m in moves if m.feed is not None]
    assert all(m.feed == 1000.0 for m in g1)
    first = moves[:4]
    assert [(m.x, m.power) for m in first] == [(-2.0, 0.0), (0.0, 0.0), (10.0, 0.5), (12.0, 0.0)]


@pytest.mark.case("F-01")
def test_bidirectional_overscan_leads_outward() -> None:
    moves, _ = plan_fill([[_rect(0, 0, 10, 2)]], _st(overscan_mm=1.5))
    row1 = [m for m in moves if m.y == 1.0]
    assert (row1[0].x, row1[0].feed) == (11.5, None)
    assert (row1[-1].x, row1[-1].power, row1[-1].feed) == (-1.5, 0.0, 1000.0)


@pytest.mark.case("F-02")
def test_donut_hole_unburned() -> None:
    outer, hole = _rect(0, 0, 20, 20), _rect(5, 5, 15, 15)
    moves, _ = plan_fill([[outer, hole]], _st(line_interval_mm=0.5, overscan_mm=1.0))
    burns = _burns(moves)
    assert burns
    for x0, y0, x1, _y1 in burns:
        assert not (5 < (x0 + x1) / 2 < 15 and 5 < y0 < 15)
    assert any(y0 == 10.0 for _, y0, _, _ in burns)
    # row inside hole band: two separate segments per row
    row = [b for b in burns if b[1] == 10.0]
    assert len(row) == 2


@pytest.mark.case("F-02")
def test_small_gap_traversed_large_gap_rapids() -> None:
    shape = [_rect(0, 0, 8, 3), _rect(10, 0, 20, 3)]
    small, _ = plan_fill([shape], _st(overscan_mm=1.0))
    # gap 2 <= 2*overscan: no rapid within a row (only 1 rapid per scanline)
    assert sum(1 for m in small if m.feed is None) == 3
    big, _ = plan_fill([shape], _st(overscan_mm=0.5))
    assert sum(1 for m in big if m.feed is None) == 6


@pytest.mark.case("F-02")
def test_overlapping_groups_union_no_double_burn() -> None:
    a, b = _rect(0, 0, 10, 10), _rect(5, 0, 15, 10)
    moves, _ = plan_fill([[a], [b]], _st())
    burns = _burns(moves)
    assert len(burns) == 10
    assert sorted((min(s[0], s[2]), max(s[0], s[2])) for s in burns) == [(0.0, 15.0)] * 10


@pytest.mark.case("F-02")
def test_group_inside_other_group_not_a_hole() -> None:
    moves, _ = plan_fill([[_rect(0, 0, 10, 10)], [_rect(3, 3, 6, 6)]], _st())
    assert len(_burns(moves)) == 10
    assert all(abs(s[2] - s[0]) == 10.0 for s in _burns(moves))


@pytest.mark.case("F-03")
@pytest.mark.parametrize("angle", [45.0, 90.0, 135.0])
def test_rotated_scan_geometry(angle: float) -> None:
    sq = _rect(0, 0, 20, 20)
    moves, _ = plan_fill([[sq]], _st(angle_deg=angle, line_interval_mm=0.7))
    burns = _burns(moves)
    assert burns
    a = math.radians(angle)
    for x0, y0, x1, y1 in burns:
        for x, y in ((x0, y0), (x1, y1)):
            assert -1e-6 <= x <= 20 + 1e-6
            assert -1e-6 <= y <= 20 + 1e-6
        dx, dy = x1 - x0, y1 - y0
        length = math.hypot(dx, dy)
        assert length > 0
        assert abs(dx * math.sin(a) - dy * math.cos(a)) < 1e-6 * max(1.0, length)
        # lines lie on rotated grid: perpendicular offset is a multiple of interval
        off = -x0 * math.sin(a) + y0 * math.cos(a)
        assert abs(off / 0.7 - round(off / 0.7)) < 1e-6


@pytest.mark.case("F-03")
def test_angle_90_runs_vertical() -> None:
    moves, _ = plan_fill([[_rect(0, 0, 10, 10)]], _st(angle_deg=90.0))
    burns = _burns(moves)
    assert len(burns) == 10
    assert all(b[0] == b[2] and abs(b[3] - b[1]) == 10.0 for b in burns)


@pytest.mark.case("F-03")
def test_fine_interval_bounded_and_fast() -> None:
    t0 = time.perf_counter()
    moves, _ = plan_fill([[_rect(0, 0, 100, 100)]], _st(line_interval_mm=0.01))
    assert time.perf_counter() - t0 < 5.0
    assert len(_burns(moves)) == 10000
    assert len(moves) <= 10000 * 4 + 10


@pytest.mark.case("F-04")
def test_open_path_warns_and_ignored() -> None:
    open_p = Polyline((Pt(0, 0), Pt(10, 0), Pt(10, 10)), False)
    moves, warns = plan_fill([[open_p], [_rect(0, 0, 4, 4)]], _st())
    assert [w.code for w in warns] == ["OPEN_PATH_FILL"]
    assert warns[0].shape_id is None
    assert len(_burns(moves)) == 4
    m2, w2 = plan_fill([[open_p, open_p]], _st())
    assert (m2, len(w2)) == ([], 2)


@pytest.mark.case("F-05")
def test_diamond_vertex_on_grid_line() -> None:
    d = _poly((5, 0), (10, 5), (5, 10), (0, 5))
    moves, _ = plan_fill([[d]], _st())
    burns = _burns(moves)
    by_y = {b[1]: b for b in burns}
    assert len(burns) == len(by_y)  # one segment per row, no duplicates
    assert sorted(by_y) == [float(k) for k in range(1, 10)]  # apex rows add nothing
    mid = by_y[5.0]
    assert abs(mid[2] - mid[0]) == 10.0
    for y, b in by_y.items():
        assert abs(abs(b[2] - b[0]) - 2 * (5 - abs(y - 5))) < 1e-9


@pytest.mark.case("F-05")
def test_triangle_apex_on_grid_line_no_spurious_segment() -> None:
    tri = _poly((0, 0), (10, 0), (5, 4))
    moves, _ = plan_fill([[tri]], _st())
    ys = [b[1] for b in _burns(moves)]
    assert ys == [0.0, 1.0, 2.0, 3.0]  # apex row y=4 excluded (half-open), bottom included


def test_empty_and_degenerate() -> None:
    assert plan_fill([], _st()) == ([], [])
    assert plan_fill([[]], _st()) == ([], [])
    flat = _poly((0, 0), (10, 0), (5, 0))
    assert plan_fill([[flat]], _st()) == ([], [])
    two = Polyline((Pt(0, 0), Pt(1, 1)), True)
    assert plan_fill([[two]], _st()) == ([], [])


def test_explicit_closing_point_and_determinism() -> None:
    r = Polyline((*_rect(0, 0, 10, 10).pts, Pt(0, 0)), True)
    a = plan_fill([[r]], _st())
    assert a == plan_fill([[r]], _st())
    assert len(_burns(a[0])) == 10


def test_even_odd_overlapping_contours_in_group() -> None:
    rings = [_rect(0, 0, 10, 10), _rect(5, 0, 15, 10)]
    moves, _ = plan_fill([rings], _st())
    # overlap region (x 5..10) is a hole under even-odd: two segments per row
    assert len(_burns(moves)) == 20
    assert not _inside_even_odd(7.5, 5, rings)
