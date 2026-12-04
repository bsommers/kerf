"""Unit tests for the raster planner (R-01..R-05, R-07)."""

from __future__ import annotations

from pathlib import Path

import numpy as np
import pytest

from kerf.core.document import CutSettings
from kerf.core.geometry import rotate_deg
from kerf.plan.raster import dither_bitmap, plan_raster

GOLDEN = Path(__file__).resolve().parent.parent / "golden"
ID = (1.0, 0.0, 0.0, 1.0, 0.0, 0.0)


def _st(**kw: float | int | str | bool) -> CutSettings:
    base: dict[str, float | int | str | bool] = {
        "speed_mm_min": 3000.0,
        "power_max_pct": 80.0,
        "line_interval_mm": 1.0,
        "dither": "threshold",
        "overscan_mm": 0.0,
    }
    base.update(kw)
    return CutSettings.model_validate(base)


def _gradient() -> np.ndarray:
    x = np.linspace(0, 255, 64)[None, :]
    y = np.linspace(0, 60, 64)[:, None]
    return np.clip(x + y - 30, 0, 255).astype(np.uint8)


@pytest.mark.case("R-01")
def test_checker_threshold_runs() -> None:
    img = np.array(
        [[0, 255, 0, 255], [255, 0, 255, 0], [0, 0, 255, 255], [255, 255, 255, 255]],
        dtype=np.uint8,
    )
    rr = plan_raster(img, ID, 4.0, 4.0, _st(bidirectional=False))
    rows = list(rr.rows())
    assert len(rows) == 3  # last row all white: no row
    assert [r.y for r in rows] == [3.5, 2.5, 1.5]
    assert rows[0].x0.tolist() == [0.0, 2.0]
    assert rows[0].x1.tolist() == [1.0, 3.0]
    assert rows[1].x0.tolist() == [1.0, 3.0]
    assert rows[1].x1.tolist() == [2.0, 4.0]
    assert rows[2].x0.tolist() == [0.0]
    assert rows[2].x1.tolist() == [2.0]
    assert all(r.power.tolist() == [pytest.approx(0.8)] * len(r.x0) for r in rows)
    assert rr.feed == 3000.0
    assert rr.overscan_mm == 0.0
    assert rr.transform == ID


@pytest.mark.case("R-01")
def test_reiterable_and_bidirectional_alternates_on_emitted_rows() -> None:
    img = np.array([[0], [255], [0], [0]], dtype=np.uint8)
    rr = plan_raster(img, ID, 1.0, 4.0, _st())
    a = [(r.y, r.reverse) for r in rr.rows()]
    assert a == [(3.5, False), (1.5, True), (0.5, False)]
    assert a == [(r.y, r.reverse) for r in rr]


@pytest.mark.case("R-02")
def test_grayscale_power() -> None:
    img = np.array([[0, 64, 128, 254, 255]], dtype=np.uint8)
    st = _st(dither="grayscale", power_min_pct=10.0, power_max_pct=60.0)
    (row,) = list(plan_raster(img, ID, 5.0, 1.0, st).rows())
    exp = [0.10 + 0.50 * (1 - v / 255) for v in (0, 64, 128, 254)]
    assert row.x0.tolist() == [0.0, 1.0, 2.0, 3.0]
    assert row.x1.tolist() == [1.0, 2.0, 3.0, 4.0]  # 255 skipped
    assert row.power == pytest.approx(exp)
    assert row.power[0] == pytest.approx(0.6)


@pytest.mark.case("R-03")
@pytest.mark.parametrize("mode", ["floyd_steinberg", "jarvis"])
def test_dither_golden(mode: str) -> None:
    bm = dither_bitmap(_gradient(), 6.4, 6.4, _st(dither=mode, line_interval_mm=0.1))
    assert bm.shape == (64, 64)
    assert bm.dtype == np.bool_
    again = dither_bitmap(_gradient(), 6.4, 6.4, _st(dither=mode, line_interval_mm=0.1))
    assert np.array_equal(bm, again)
    golden = np.load(GOLDEN / f"raster_{mode}.npy")
    assert np.array_equal(bm, golden)
    assert 0.2 < bm.mean() < 0.8  # sanity: roughly half-toned


@pytest.mark.case("R-03")
def test_negative_inverts() -> None:
    img = np.array([[0, 255]], dtype=np.uint8)
    (row,) = list(plan_raster(img, ID, 2.0, 1.0, _st(negative=True)).rows())
    assert row.x0.tolist() == [1.0]
    assert row.x1.tolist() == [2.0]
    a = dither_bitmap(_gradient(), 6.4, 6.4, _st(dither="jarvis", line_interval_mm=0.1))
    b = dither_bitmap(
        255 - _gradient(), 6.4, 6.4, _st(dither="jarvis", negative=True, line_interval_mm=0.1)
    )
    assert np.array_equal(a, b)


@pytest.mark.case("R-04")
def test_resample_to_line_interval() -> None:
    img = np.zeros((7, 5), dtype=np.uint8)
    rr = plan_raster(img, ID, 10.0, 10.0, _st(line_interval_mm=0.1, bidirectional=False))
    rows = list(rr.rows())
    assert len(rows) == 100
    assert rows[0].y == pytest.approx(9.95)
    assert rows[-1].y == pytest.approx(0.05)
    assert rows[0].x0.tolist() == [0.0]
    assert rows[0].x1[0] == pytest.approx(10.0)


@pytest.mark.case("R-05")
def test_one_by_one_and_all_white() -> None:
    (row,) = list(plan_raster(np.zeros((1, 1), np.uint8), ID, 1.0, 1.0, _st()).rows())
    assert (row.y, row.x0.tolist(), row.x1.tolist()) == (0.5, [0.0], [1.0])
    white = plan_raster(np.full((4, 4), 255, np.uint8), ID, 4.0, 4.0, _st())
    assert list(white.rows()) == []
    assert white.burn_bounds() is None
    for mode in ("floyd_steinberg", "jarvis", "grayscale"):
        w = plan_raster(np.full((4, 4), 255, np.uint8), ID, 4.0, 4.0, _st(dither=mode))
        assert w.burn_bounds() is None


@pytest.mark.case("R-05")
def test_rotated_placement_in_transform_only() -> None:
    img = np.zeros((2, 2), dtype=np.uint8)
    place = rotate_deg(90.0)
    rr = plan_raster(img, place, 2.0, 2.0, _st())
    assert rr.transform == place
    assert [r.y for r in rr.rows()] == [1.5, 0.5]  # rows stay local
    b = rr.burn_bounds()
    assert b is not None
    assert b.x0 == pytest.approx(-1.5)
    assert b.x1 == pytest.approx(-0.5)
    assert b.y0 == pytest.approx(0.0)
    assert b.y1 == pytest.approx(2.0)


@pytest.mark.case("R-07")
def test_same_power_runs_merge_and_distinct_powers_split() -> None:
    img = np.array([[0, 0, 0, 255, 100, 100, 200]], dtype=np.uint8)
    (row,) = list(plan_raster(img, ID, 7.0, 1.0, _st(dither="grayscale")).rows())
    assert row.x0.tolist() == [0.0, 4.0, 6.0]
    assert row.x1.tolist() == [3.0, 6.0, 7.0]
    (r2,) = list(plan_raster(img, ID, 7.0, 1.0, _st()).rows())  # threshold: all burns same power
    assert r2.x0.tolist() == [0.0, 4.0]
    assert r2.x1.tolist() == [3.0, 6.0]


@pytest.mark.case("R-07")
def test_short_clipped_run_dropped_but_merged_when_adjacent() -> None:
    # width 2.5 at interval 1 -> round() = 2 px; width 2.6 -> 3 px, last clipped to 0.6 wide
    iso = np.array([[255, 255, 0]], dtype=np.uint8)
    rr = plan_raster(iso, ID, 2.6, 1.0, _st())
    assert list(rr.rows()) == []  # lone 0.6 mm run is shorter than the interval
    adj = np.array([[255, 0, 0]], dtype=np.uint8)
    (row,) = list(plan_raster(adj, ID, 2.6, 1.0, _st()).rows())
    assert row.x0.tolist() == [1.0]
    assert row.x1.tolist() == [pytest.approx(2.6)]
