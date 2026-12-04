"""Unit tests for shapes -> polylines and the line planner (P-01..P-05)."""

from __future__ import annotations

import math
from uuid import uuid4

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from kerf.core.document import (
    CutSettings,
    EllipseShape,
    ImageShape,
    PathShape,
    PolygonShape,
    RectShape,
    TextShape,
)
from kerf.core.geometry import Polyline, Pt, bounds, rotate_deg, translate
from kerf.plan.ir import Move, PlanWarning, Toolpath
from kerf.plan.line import plan_line
from kerf.plan.shapes import shape_to_polylines

NO_DB = settings(database=None, deadline=None)


def _rect(x0: float, y0: float, x1: float, y1: float, *, ccw: bool = True) -> Polyline:
    pts = [Pt(x0, y0), Pt(x1, y0), Pt(x1, y1), Pt(x0, y1)]
    if not ccw:
        pts.reverse()
    return Polyline(tuple(pts), True)


def _settings(**kw: float | int) -> CutSettings:
    base: dict[str, float | int] = {"speed_mm_min": 600.0, "power_max_pct": 50.0}
    base.update(kw)
    return CutSettings.model_validate(base)


def _travel(moves: list[Move]) -> float:
    x = y = 0.0
    total = 0.0
    for m in moves:
        if m.feed is None:
            total += math.hypot(m.x - x, m.y - y)
        x, y = m.x, m.y
    return total


def _burn_bounds(moves: list[Move]) -> tuple[float, float, float, float]:
    xs = [m.x for m in moves if m.feed is not None]
    ys = [m.y for m in moves if m.feed is not None]
    return min(xs), min(ys), max(xs), max(ys)


def _cut_order(moves: list[Move]) -> list[tuple[float, float]]:
    """First burn-target of each path (the rapid destination)."""
    return [(m.x, m.y) for m in moves if m.feed is None]


def test_ir_types_frozen() -> None:
    m = Move(1.0, 2.0, 0.5, None)
    with pytest.raises(AttributeError):
        m.x = 3.0  # type: ignore[misc]
    assert not hasattr(m, "__dict__")
    tp = Toolpath("L1", "line", "M4", False, (m,))
    assert tp.moves[0] is m
    w = PlanWarning("TINY_SEGMENT", "msg", None)
    assert w.code == "TINY_SEGMENT"


@pytest.mark.case("P-01")
def test_rect_with_transform_bounds() -> None:
    s = RectShape(id=uuid4(), layer_id="L", w=20, h=10, transform=(1.0, 0.0, 0.0, 1.0, 5.0, 7.0))
    b = bounds(shape_to_polylines(s))
    assert b is not None
    assert (b.x0, b.y0, b.x1, b.y1) == pytest.approx((5, 7, 25, 17))


@pytest.mark.case("P-01")
def test_rect_rotated_bounds() -> None:
    s = RectShape(id=uuid4(), layer_id="L", w=20, h=10, transform=rotate_deg(90))
    b = bounds(shape_to_polylines(s))
    assert b is not None
    assert (b.x0, b.y0, b.x1, b.y1) == pytest.approx((-10, 0, 0, 20), abs=1e-9)


@pytest.mark.case("P-01")
def test_rounded_rect_bounds_and_corner_cut() -> None:
    s = RectShape(id=uuid4(), layer_id="L", w=20, h=10, corner_radius=3)
    polys = shape_to_polylines(s)
    assert len(polys) == 1
    assert polys[0].closed
    b = bounds(polys)
    assert b is not None
    assert (b.x0, b.y0, b.x1, b.y1) == pytest.approx((0, 0, 20, 10))
    assert Pt(0, 0) not in polys[0].pts  # corner is rounded off
    assert len(polys[0].pts) > 8


@pytest.mark.case("P-01")
def test_ellipse_bounds() -> None:
    s = EllipseShape(id=uuid4(), layer_id="L", rx=12, ry=5)
    b = bounds(shape_to_polylines(s))
    assert b is not None
    assert (b.x0, b.y0, b.x1, b.y1) == pytest.approx((-12, -5, 12, 5), abs=1e-6)


@pytest.mark.case("P-01")
def test_polygon_and_star() -> None:
    p = PolygonShape(id=uuid4(), layer_id="L", sides=6, radius=10)
    pp = shape_to_polylines(p)
    assert len(pp) == 1
    assert pp[0].closed
    assert len(pp[0].pts) == 6
    assert all(math.hypot(q.x, q.y) == pytest.approx(10) for q in pp[0].pts)
    st_ = PolygonShape(id=uuid4(), layer_id="L", sides=5, radius=10, star_inner_ratio=0.5)
    sp = shape_to_polylines(st_)[0]
    assert len(sp.pts) == 10
    radii = sorted(round(math.hypot(q.x, q.y), 6) for q in sp.pts)
    assert radii[0] == pytest.approx(5)
    assert radii[-1] == pytest.approx(10)


@pytest.mark.case("P-01")
def test_path_text_image() -> None:
    d = "M0 0 L10 0 L10 5 Z"
    path = PathShape(id=uuid4(), layer_id="L", d=d, transform=translate(1, 1))
    b = bounds(shape_to_polylines(path))
    assert b is not None
    assert (b.x0, b.y0, b.x1, b.y1) == pytest.approx((1, 1, 11, 6))
    text = TextShape(
        id=uuid4(),
        layer_id="L",
        text="I",
        font_family="x",
        font_style="r",
        size_mm=5,
        align="left",
        outline_d="M0 0 L2 0 L2 4 L0 4 Z",
    )
    tb = bounds(shape_to_polylines(text))
    assert tb is not None
    assert (tb.x1, tb.y1) == pytest.approx((2, 4))
    img = ImageShape(id=uuid4(), layer_id="L", asset="0" * 64, w_mm=5, h_mm=5)
    assert shape_to_polylines(img) == []


@pytest.mark.case("P-02")
def test_passes_repeat_with_feed_and_power() -> None:
    st_ = _settings(passes=3, speed_mm_min=900.0, power_max_pct=40.0)
    moves, warns = plan_line([_rect(0, 0, 10, 5)], st_, inner_first=True, optimize=True)
    assert warns == []
    one = moves[: len(moves) // 3]
    assert moves == one * 3
    assert one[0] == Move(0.0, 0.0, 0.0, None)
    burns = one[1:]
    assert len(burns) == 4  # 3 edges + closing edge
    assert all(m.feed == 900.0 and m.power == pytest.approx(0.4) for m in burns)
    assert (burns[-1].x, burns[-1].y) == (0.0, 0.0)


@pytest.mark.case("P-02")
def test_open_path_not_closed() -> None:
    line = Polyline((Pt(0, 0), Pt(5, 0), Pt(5, 5)), False)
    moves, _ = plan_line([line], _settings(), inner_first=True, optimize=False)
    assert moves == [
        Move(0.0, 0.0, 0.0, None),
        Move(5.0, 0.0, 0.5, 600.0),
        Move(5.0, 5.0, 0.5, 600.0),
    ]


@pytest.mark.case("P-03")
def test_inner_first_three_deep() -> None:
    outer = _rect(0, 0, 100, 100)
    mid = _rect(10, 10, 90, 90)
    inner = _rect(20, 20, 40, 40)
    moves, _ = plan_line([outer, mid, inner], _settings(), inner_first=True, optimize=False)
    assert _cut_order(moves) == [(20, 20), (10, 10), (0, 0)]
    moves2, _ = plan_line([outer, mid, inner], _settings(), inner_first=True, optimize=True)
    starts = _cut_order(moves2)
    assert starts[0] == (20, 20)
    assert len(starts) == 3
    assert starts[-1] in {(0, 0), (100, 0), (100, 100), (0, 100)}


@pytest.mark.case("P-03")
def test_inner_first_off_keeps_input_order() -> None:
    outer = _rect(0, 0, 100, 100)
    inner = _rect(20, 20, 40, 40)
    moves, _ = plan_line([outer, inner], _settings(), inner_first=False, optimize=False)
    assert _cut_order(moves) == [(0, 0), (20, 20)]


@pytest.mark.case("P-03")
def test_inner_first_multiple_holes_and_sibling() -> None:
    outer = _rect(0, 0, 100, 100)
    h1 = _rect(10, 10, 20, 20)
    h2 = _rect(60, 60, 70, 70)
    other = _rect(200, 0, 210, 10)
    moves, _ = plan_line([outer, other, h1, h2], _settings(), inner_first=True, optimize=True)
    order = _cut_order(moves)
    assert len(order) == 4

    def is_outer(p: tuple[float, float]) -> bool:
        return p[0] in (0, 100) and p[1] in (0, 100)

    outer_i = next(i for i, p in enumerate(order) if is_outer(p))
    holes = [i for i, p in enumerate(order) if 10 <= p[0] <= 70 and 10 <= p[1] <= 70]
    assert len(holes) == 2
    assert max(holes) < outer_i


@pytest.mark.case("P-04")
def test_optimize_picks_nearest_start_vertex() -> None:
    far = _rect(50, 50, 60, 60)
    near = _rect(1, 1, 5, 5)
    moves, _ = plan_line([far, near], _settings(), inner_first=False, optimize=True)
    first = _cut_order(moves)[0]
    assert first == (1, 1)


@pytest.mark.case("P-04")
@given(
    st.lists(
        st.tuples(
            st.floats(0, 200),
            st.floats(0, 200),
            st.floats(1, 20),
            st.floats(1, 20),
        ),
        min_size=1,
        max_size=12,
    )
)
@NO_DB
def test_optimize_never_worse(items: list[tuple[float, float, float, float]]) -> None:
    polys = [_rect(x, y, x + w, y + h) for x, y, w, h in items]
    base, _ = plan_line(polys, _settings(), inner_first=False, optimize=False)
    opt, _ = plan_line(polys, _settings(), inner_first=False, optimize=True)
    assert _travel(opt) <= _travel(base) + 1e-6
    assert len(opt) == len(base)


@pytest.mark.case("P-05")
@pytest.mark.parametrize("ccw", [True, False])
def test_kerf_grows_rect(ccw: bool) -> None:
    moves, warns = plan_line(
        [_rect(0, 0, 10, 10, ccw=ccw)],
        _settings(kerf_offset_mm=0.1),
        inner_first=True,
        optimize=True,
    )
    assert warns == []
    assert _burn_bounds(moves) == pytest.approx((-0.1, -0.1, 10.1, 10.1), abs=1e-3)


@pytest.mark.case("P-05")
def test_kerf_negative_shrinks_rect() -> None:
    moves, warns = plan_line([_rect(0, 0, 10, 10)], _settings(kerf_offset_mm=-0.1), True, True)
    assert warns == []
    assert _burn_bounds(moves) == pytest.approx((0.1, 0.1, 9.9, 9.9), abs=1e-3)


@pytest.mark.case("P-05")
def test_kerf_collapse_warns_and_skips() -> None:
    tiny = _rect(0, 0, 0.1, 0.1)
    big = _rect(20, 20, 40, 40)
    moves, warns = plan_line([tiny, big], _settings(kerf_offset_mm=-0.2), True, True)
    assert [w.code for w in warns] == ["TINY_SEGMENT"]
    assert _burn_bounds(moves) == pytest.approx((20.2, 20.2, 39.8, 39.8), abs=1e-3)


@pytest.mark.case("P-05")
def test_kerf_hole_moves_opposite() -> None:
    outer = _rect(0, 0, 100, 100)
    hole = _rect(40, 40, 60, 60)
    moves, _ = plan_line([outer, hole], _settings(kerf_offset_mm=0.5), True, False)
    xs = sorted({round(m.x, 3) for m in moves if m.feed is not None})
    assert xs == [-0.5, 40.5, 59.5, 100.5]


@pytest.mark.case("P-05")
def test_kerf_ignores_open_paths() -> None:
    line = Polyline((Pt(0, 0), Pt(5, 0)), False)
    moves, warns = plan_line([line], _settings(kerf_offset_mm=1.0), True, True)
    assert warns == []
    assert moves[-1] == Move(5.0, 0.0, 0.5, 600.0)
    assert len(moves) == 2


def test_empty_input() -> None:
    assert plan_line([], _settings(), True, True) == ([], [])
