"""Unit tests for rotary helpers (X-01, X-02)."""

from __future__ import annotations

import math

import pytest

from kerf.core.geometry import Pt, bounds
from kerf.plan.rotary import calibrated_y_scale, initial_y_scale, rotary_test_doc
from kerf.plan.shapes import shape_to_polylines


@pytest.mark.case("X-01")
def test_initial_y_scale_formula() -> None:
    assert initial_y_scale(3200, 20, 80) == pytest.approx(3200 / (math.pi * 20 * 80), rel=1e-12)


@pytest.mark.case("X-01")
@pytest.mark.parametrize("args", [(0, 20, 80), (3200, 0, 80), (3200, 20, -1)])
def test_initial_y_scale_rejects_nonpositive(args: tuple[float, float, float]) -> None:
    with pytest.raises(ValueError, match=r"positive|range"):
        initial_y_scale(*args)


@pytest.mark.case("X-02")
def test_calibrated_y_scale() -> None:
    assert calibrated_y_scale(1.2, 100, 98) == pytest.approx(1.2 * 100 / 98)


@pytest.mark.case("X-02")
@pytest.mark.parametrize("measured", [0.0, -5.0, 300.0, 40.0])
def test_calibrated_y_scale_rejects(measured: float) -> None:
    with pytest.raises(ValueError, match=r"positive|range"):
        calibrated_y_scale(1.0, 100, measured)


@pytest.mark.case("X-02")
def test_calibrated_y_scale_boundaries_ok() -> None:
    assert calibrated_y_scale(1.0, 100, 200) == pytest.approx(0.5)
    assert calibrated_y_scale(1.0, 100, 50) == pytest.approx(2.0)


def test_rotary_test_doc_has_line_of_requested_length() -> None:
    doc = rotary_test_doc(80)
    assert doc.layers
    assert doc.shapes
    polys = [p for s in doc.shapes for p in shape_to_polylines(s)]
    b = bounds(polys)
    assert b is not None
    assert b.height == pytest.approx(80)
    assert Pt(0, 0) in [p for poly in polys for p in poly.pts]
