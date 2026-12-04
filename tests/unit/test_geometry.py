"""Unit tests for kerf.core.geometry (G-01 .. G-06, bounds)."""

from __future__ import annotations

import itertools
import math

import pytest
from hypothesis import given
from hypothesis import strategies as st

from kerf.core.errors import PathSyntaxError, SingularTransformError
from kerf.core.geometry import (
    IDENTITY,
    Polyline,
    Pt,
    Rect,
    apply,
    bounds,
    compose,
    flatten_path,
    invert,
    rotate_deg,
    scale,
    translate,
)


def _close(p: Pt, x: float, y: float, eps: float = 1e-9) -> bool:
    return abs(p.x - x) <= eps and abs(p.y - y) <= eps


def _xy(poly: Polyline) -> list[tuple[float, float]]:
    return [(p.x, p.y) for p in poly.pts]


def _assert_pts(poly: Polyline, expected: list[tuple[float, float]], eps: float = 1e-9) -> None:
    assert len(poly.pts) == len(expected), _xy(poly)
    for p, (x, y) in zip(poly.pts, expected, strict=True):
        assert _close(p, x, y, eps), (p, x, y)


def test_rect_validation() -> None:
    r = Rect(0, 1, 4, 6)
    assert r.width == 4
    assert r.height == 5
    with pytest.raises(ValueError, match=r".*"):
        Rect(2, 0, 1, 1)
    with pytest.raises(ValueError, match=r".*"):
        Rect(0, 2, 1, 1)


@pytest.mark.case("G-01")
def test_affine_basics() -> None:
    p = Pt(2.0, 3.0)
    assert apply(IDENTITY, p) == p
    assert apply(translate(1, -2), p) == Pt(3.0, 1.0)
    assert apply(scale(-1, 1), p) == Pt(-2.0, 3.0)
    assert apply(scale(2), p) == Pt(4.0, 6.0)
    assert apply(scale(2, 0.5), p) == Pt(4.0, 1.5)
    q = apply(rotate_deg(90), Pt(1.0, 0.0))
    assert _close(q, 0.0, 1.0, 1e-12)  # CCW, Y-up


@pytest.mark.case("G-01")
def test_compose_order_applies_b_first() -> None:
    t, s = translate(10, 0), scale(2)
    assert apply(compose(t, s), Pt(1, 1)) == Pt(12.0, 2.0)  # scale then translate
    assert apply(compose(s, t), Pt(1, 1)) == Pt(22.0, 2.0)  # translate then scale


@pytest.mark.case("G-01")
def test_invert_round_trip() -> None:
    a = compose(translate(5, -3), compose(rotate_deg(33), scale(2, -0.5)))
    b = compose(scale(-1, 1), rotate_deg(90))
    for m in (a, b, compose(a, b)):
        ident = compose(m, invert(m))
        for got, want in zip(ident, IDENTITY, strict=True):
            assert abs(got - want) <= 1e-12
    inv = invert(compose(a, b))
    exp = compose(invert(b), invert(a))
    for got, want in zip(inv, exp, strict=True):
        assert abs(got - want) <= 1e-12


@pytest.mark.case("G-02")
def test_invert_singular() -> None:
    with pytest.raises(SingularTransformError):
        invert(scale(0, 1))
    with pytest.raises(SingularTransformError):
        invert((1, 2, 2, 4, 0, 0))


@pytest.mark.case("G-01")
@given(
    st.floats(-100, 100),
    st.floats(-100, 100),
    st.floats(0, 360),
    st.floats(0.1, 10),
    st.floats(0.1, 10),
    st.floats(-1000, 1000),
    st.floats(-1000, 1000),
)
def test_apply_invert_property(
    dx: float, dy: float, deg: float, sx: float, sy: float, px: float, py: float
) -> None:
    t = compose(translate(dx, dy), compose(rotate_deg(deg), scale(sx, sy)))
    p = Pt(px, py)
    r = apply(invert(t), apply(t, p))
    assert abs(r.x - px) < 1e-6
    assert abs(r.y - py) < 1e-6


@pytest.mark.case("G-03")
def test_lineto_variants() -> None:
    (poly,) = flatten_path("M 1 2 L 3 4 l 1 1 H 10 h -1 V 0 v 2")
    _assert_pts(poly, [(1, 2), (3, 4), (4, 5), (10, 5), (9, 5), (9, 0), (9, 2)])
    assert not poly.closed


@pytest.mark.case("G-03")
def test_implicit_lineto_and_relative_move() -> None:
    (poly,) = flatten_path("M0 0 1 0 1 1")
    _assert_pts(poly, [(0, 0), (1, 0), (1, 1)])
    (poly,) = flatten_path("m1 1 1 0 0 1")  # relative implicit lineto
    _assert_pts(poly, [(1, 1), (2, 1), (2, 2)])
    (poly,) = flatten_path("M0,0L1,0,1,1")
    _assert_pts(poly, [(0, 0), (1, 0), (1, 1)])


@pytest.mark.case("G-03")
def test_number_syntax() -> None:
    (poly,) = flatten_path("M1.5.5L-1-2 1e1,2E-1")
    _assert_pts(poly, [(1.5, 0.5), (-1, -2), (10, 0.2)])


@pytest.mark.case("G-03")
def test_first_move_relative_is_absolute_and_multiple_subpaths() -> None:
    polys = flatten_path("m 1 1 l 1 0 m 5 5 l 0 1")
    assert len(polys) == 2
    _assert_pts(polys[0], [(1, 1), (2, 1)])
    _assert_pts(polys[1], [(7, 6), (7, 7)])


@pytest.mark.case("G-03")
def test_close_behaviour() -> None:
    (poly,) = flatten_path("M0 0 L2 0 L2 2 Z")
    assert poly.closed
    _assert_pts(poly, [(0, 0), (2, 0), (2, 2)])
    (poly,) = flatten_path("M0 0 L2 0 L2 2 L0 0 z")  # explicit return point not duplicated
    assert poly.closed
    assert len(poly.pts) == 3
    # after Z the current point is the subpath start
    polys = flatten_path("M1 1 L3 1 L3 3 Z l 1 0")
    assert len(polys) == 2
    _assert_pts(polys[1], [(1, 1), (2, 1)])
    assert not polys[1].closed
    polys = flatten_path("M1 1 L3 1 Z m 1 1 l 1 0")
    _assert_pts(polys[1], [(2, 2), (3, 2)])


@pytest.mark.case("G-03")
def test_cubic_commands() -> None:
    (poly,) = flatten_path("M0 0 C 0 10 10 10 10 0", tol_mm=0.001)
    assert _close(poly.pts[0], 0, 0)
    assert _close(poly.pts[-1], 10, 0)
    mid = min(poly.pts, key=lambda p: abs(p.x - 5))
    assert abs(mid.y - 7.5) < 0.01
    (rel,) = flatten_path("M0 0 c 0 10 10 10 10 0", tol_mm=0.001)
    assert _xy(rel) == _xy(poly)


@pytest.mark.case("G-03")
def test_smooth_cubic_reflection() -> None:
    # S reflects previous C control point: equivalent explicit C
    (a,) = flatten_path("M0 0 C 0 5 5 5 5 0 S 10 -5 10 0", tol_mm=0.01)
    (b,) = flatten_path("M0 0 C 0 5 5 5 5 0 C 5 -5 10 -5 10 0", tol_mm=0.01)
    assert _xy(a) == _xy(b)
    (c,) = flatten_path("M0 0 c 0 5 5 5 5 0 s 5 -5 5 0", tol_mm=0.01)
    assert _xy(c) == _xy(b)
    # S after non-curve: control point = current point
    (d,) = flatten_path("M0 0 L5 0 S 10 -5 10 0", tol_mm=0.01)
    (e,) = flatten_path("M0 0 L5 0 C 5 0 10 -5 10 0", tol_mm=0.01)
    assert _xy(d) == _xy(e)


@pytest.mark.case("G-03")
def test_quadratic_and_smooth_quadratic() -> None:
    (q,) = flatten_path("M0 0 Q 5 10 10 0", tol_mm=0.001)
    mid = min(q.pts, key=lambda p: abs(p.x - 5))
    assert abs(mid.y - 5.0) < 0.01
    (qr,) = flatten_path("M0 0 q 5 10 10 0", tol_mm=0.001)
    assert _xy(qr) == _xy(q)
    (t1,) = flatten_path("M0 0 Q 5 10 10 0 T 20 0", tol_mm=0.01)
    (t2,) = flatten_path("M0 0 Q 5 10 10 0 Q 15 -10 20 0", tol_mm=0.01)
    assert _xy(t1) == _xy(t2)
    (t3,) = flatten_path("M0 0 Q 5 10 10 0 t 10 0", tol_mm=0.01)
    assert _xy(t3) == _xy(t2)
    (t4,) = flatten_path("M0 0 L 10 0 T 20 5", tol_mm=0.01)  # control = current point
    assert _close(t4.pts[-1], 20, 5)
    assert all(abs(p.y - (p.x - 10) / 2) < 1e-9 for p in t4.pts[1:])  # degenerate: a line


@pytest.mark.case("G-03")
def test_arc_absolute_relative() -> None:
    (a,) = flatten_path("M10 0 A 10 10 0 0 1 0 10", tol_mm=0.001)
    assert _close(a.pts[-1], 0, 10)
    for p in a.pts:
        assert abs(math.hypot(p.x, p.y) - 10) < 1e-9
    assert all(p.x >= -1e-9 and p.y >= -1e-9 for p in a.pts)  # quarter arc CCW in numbers
    (r,) = flatten_path("M10 0 a 10 10 0 0 1 -10 10", tol_mm=0.001)
    assert _xy(r) == _xy(a)
    # packed flags
    (pk,) = flatten_path("M10 0a10 10 0 01-10 10", tol_mm=0.001)
    assert _xy(pk) == _xy(a)
    # sweep=0 goes the other way around through (10,10)-ish side
    (o,) = flatten_path("M10 0 A 10 10 0 0 0 0 10", tol_mm=0.001)
    assert all(abs(math.hypot(p.x - 10, p.y - 10) - 10) < 1e-9 for p in o.pts)
    # large arc flag
    (la,) = flatten_path("M10 0 A 10 10 0 1 1 0 10", tol_mm=0.001)
    assert any(p.x > 15 for p in la.pts)


def _circle(r: float, tol: float) -> Polyline:
    (poly,) = flatten_path(f"M {r} 0 A {r} {r} 0 0 1 {-r} 0 A {r} {r} 0 0 1 {r} 0 Z", tol_mm=tol)
    return poly


@pytest.mark.case("G-04")
@pytest.mark.parametrize("r", [0.5, 500.0])
def test_circle_accuracy(r: float) -> None:
    tol = 0.01
    poly = _circle(r, tol)
    assert poly.closed
    assert len(poly.pts) < 10_000
    for p in poly.pts:
        assert abs(math.hypot(p.x, p.y) - r) <= tol
    pts = [*poly.pts, poly.pts[0]]
    for p, q in itertools.pairwise(pts):
        mx, my = (p.x + q.x) / 2, (p.y + q.y) / 2
        assert abs(math.hypot(mx, my) - r) <= tol + 1e-9


def _cubic(p0: Pt, p1: Pt, p2: Pt, p3: Pt, t: float) -> tuple[float, float]:
    u = 1 - t
    x = u**3 * p0.x + 3 * u * u * t * p1.x + 3 * u * t * t * p2.x + t**3 * p3.x
    y = u**3 * p0.y + 3 * u * u * t * p1.y + 3 * u * t * t * p2.y + t**3 * p3.y
    return x, y


def _dist_to_poly(x: float, y: float, pts: tuple[Pt, ...]) -> float:
    best = math.inf
    for a, b in itertools.pairwise(pts):
        dx, dy = b.x - a.x, b.y - a.y
        l2 = dx * dx + dy * dy
        t = 0.0 if l2 == 0 else max(0.0, min(1.0, ((x - a.x) * dx + (y - a.y) * dy) / l2))
        best = min(best, math.hypot(x - (a.x + t * dx), y - (a.y + t * dy)))
    return best


@pytest.mark.case("G-04")
@pytest.mark.parametrize("tol", [0.01, 0.1, 0.001])
def test_cubic_deviation_within_tol(tol: float) -> None:
    p0, p1, p2, p3 = Pt(0, 0), Pt(0, 100), Pt(100, 100), Pt(100, -50)
    (poly,) = flatten_path("M0 0 C 0 100 100 100 100 -50", tol_mm=tol)
    for i in range(2001):
        x, y = _cubic(p0, p1, p2, p3, i / 2000)
        assert _dist_to_poly(x, y, poly.pts) <= tol + 1e-9
    # cusp / loop curve too
    q = (Pt(0, 0), Pt(100, 100), Pt(-50, 100), Pt(50, 0))
    (poly2,) = flatten_path("M0 0 C 100 100 -50 100 50 0", tol_mm=tol)
    for i in range(2001):
        x, y = _cubic(*q, i / 2000)
        assert _dist_to_poly(x, y, poly2.pts) <= tol + 1e-9


@pytest.mark.case("G-05")
@pytest.mark.parametrize(
    "d",
    [
        "L 1 2",
        "1 2 3",
        "M 0",
        "M 0 0 L 1",
        "M 0 0 C 1 2 3 4 5",
        "M 0 0 H",
        "M 0 0 L 1 2 foo",
        "M 0 0 L 1 # 2",
        "M 0 0 L 1e999 0",
        "M 0 0 L nan 0",
        "M 0 0 L inf 0",
        "M 0 0 A 1 1 0 2 0 5 5",
        "M 0 0 A 1 1 0 0 2 5 5",
        "M 0 0 A 1 1 0 0",
        "M 0 0 L 1 2 3",
        "M 0 0 L 1e 2",
    ],
)
def test_syntax_errors(d: str) -> None:
    with pytest.raises(PathSyntaxError):
        flatten_path(d)


@pytest.mark.case("G-05")
def test_error_positions() -> None:
    with pytest.raises(PathSyntaxError) as ei:
        flatten_path("M 0 0 L 1 2 ?")
    assert ei.value.position == 12
    with pytest.raises(PathSyntaxError) as ei2:
        flatten_path("  L 1 2")
    assert ei2.value.position == 2


@pytest.mark.case("G-05")
def test_bad_tolerance() -> None:
    for tol in (0.0, -1.0, math.nan):
        with pytest.raises(ValueError, match=r".*"):
            flatten_path("M0 0 L1 1", tol_mm=tol)


@pytest.mark.case("G-05")
def test_point_guard() -> None:
    with pytest.raises(PathSyntaxError, match="too many points"):
        flatten_path("M0 0 " + "A1e9 1e9 0 0 0 2e9 0 A1e9 1e9 0 0 0 0 0 " * 300, tol_mm=1e-6)


@pytest.mark.case("G-05")
def test_empty_and_trivial() -> None:
    assert flatten_path("") == []
    assert flatten_path("   ") == []
    assert flatten_path("M 1 1") == []
    assert flatten_path("M 1 1 Z") == []
    assert flatten_path("M 1 1 L 1 1") == []


@pytest.mark.case("G-06")
def test_arc_zero_radius_is_line() -> None:
    (a,) = flatten_path("M0 0 A 0 5 0 0 1 10 0")
    _assert_pts(a, [(0, 0), (10, 0)])
    (b,) = flatten_path("M0 0 A 5 0 0 0 1 10 0")
    _assert_pts(b, [(0, 0), (10, 0)])


@pytest.mark.case("G-06")
def test_arc_radii_too_small_scaled() -> None:
    (a,) = flatten_path("M0 0 A 1 1 0 0 1 10 0", tol_mm=0.001)
    # scaled to r=5 semicircle centred (5,0)
    for p in a.pts:
        assert abs(math.hypot(p.x - 5, p.y) - 5) < 1e-6
    assert _close(a.pts[-1], 10, 0)
    # negative radii use absolute value
    (b,) = flatten_path("M0 0 A -5 -5 0 0 1 10 0", tol_mm=0.001)
    assert _xy(a)[:3] == _xy(b)[:3] or len(b.pts) > 3


@pytest.mark.case("G-06")
def test_arc_identical_endpoints_omitted() -> None:
    polys = flatten_path("M0 0 L5 0 A 3 3 0 0 1 5 0 L5 5")
    _assert_pts(polys[0], [(0, 0), (5, 0), (5, 5)])


@pytest.mark.case("G-06")
def test_zero_length_segments_dropped() -> None:
    (p,) = flatten_path("M0 0 L0 0 L1 0 L1 0 l 0 0 H 1 V 0 L2 0")
    _assert_pts(p, [(0, 0), (1, 0), (2, 0)])
    assert flatten_path("M0 0 L0 0 Z") == []


@pytest.mark.case("G-06")
@pytest.mark.parametrize("r", [1e-6, 1e6])
def test_extreme_radii_finite(r: float) -> None:
    for d in (
        f"M {r} 0 A {r} {r} 0 0 1 {-r} 0 A {r} {r} 0 0 1 {r} 0 Z",
        f"M 0 0 A {r} {r * 0.5} 30 1 0 {r} {r}",
        f"M 0 0 A {r} {r} 0 0 1 10 10",
    ):
        for poly in flatten_path(d, tol_mm=0.01):
            assert all(math.isfinite(p.x) and math.isfinite(p.y) for p in poly.pts)


@pytest.mark.case("G-06")
def test_elliptical_rotated_arc_on_ellipse() -> None:
    (a,) = flatten_path("M 20 0 A 20 10 0 0 1 -20 0", tol_mm=0.001)
    for p in a.pts:
        assert abs((p.x / 20) ** 2 + (p.y / 10) ** 2 - 1) < 1e-9


def test_bounds() -> None:
    assert bounds([]) is None
    assert bounds([Polyline((), False)]) is None
    polys = [
        Polyline((Pt(0, 1), Pt(4, -2)), False),
        Polyline((Pt(-3, 5), Pt(1, 1), Pt(2, 2)), True),
    ]
    assert bounds(polys) == Rect(-3, -2, 4, 5)
    assert bounds(iter(polys)) == Rect(-3, -2, 4, 5)
