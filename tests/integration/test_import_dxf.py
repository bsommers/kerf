"""DXF import (I-02)."""

from __future__ import annotations

from pathlib import Path

import pytest
from ezdxf.document import Drawing
from ezdxf.filemanagement import new as dxf_new

from kerf.core.assets import AssetStore
from kerf.core.geometry import Rect, bounds
from kerf.core.units import Unit
from kerf.importers import ImportResult, import_file
from kerf.plan.shapes import shape_to_polylines
from tests.support.projects import make_doc


def new(units: int | None = 4) -> Drawing:
    d = dxf_new("R2010")
    if units is not None:
        d.header["$INSUNITS"] = units
    return d


def run(d: Drawing, tmp_path: Path, **kw: Unit) -> ImportResult:
    p = tmp_path / "t.dxf"
    d.saveas(p)
    return import_file(p, make_doc(), AssetStore(), **kw)


def bbox(res: ImportResult) -> Rect:
    r = bounds(pl for s in res.shapes for pl in shape_to_polylines(s, 0.001))
    assert r is not None
    return r


def approx(r: Rect, x0: float, y0: float, x1: float, y1: float, tol: float = 0.01) -> None:
    assert (r.x0, r.y0, r.x1, r.y1) == pytest.approx((x0, y0, x1, y1), abs=tol)


@pytest.mark.case("I-02")
def test_line(tmp_path: Path) -> None:
    d = new()
    d.modelspace().add_line((0, 0), (30, 40))
    res = run(d, tmp_path)
    assert len(res.shapes) == 1
    approx(bbox(res), 0, 0, 30, 40)


@pytest.mark.case("I-02")
def test_lwpolyline_with_bulge(tmp_path: Path) -> None:
    d = new()
    # bulge 1 = CCW semicircle from (0,0) to (10,0): bulges below, down to y = -5
    d.modelspace().add_lwpolyline([(0, 0, 0, 0, 1), (10, 0)])
    approx(bbox(run(d, tmp_path)), 0, -5, 10, 0, tol=0.02)


@pytest.mark.case("I-02")
def test_lwpolyline_closed_square(tmp_path: Path) -> None:
    d = new()
    d.modelspace().add_lwpolyline([(0, 0), (10, 0), (10, 10), (0, 10)], close=True)
    res = run(d, tmp_path)
    approx(bbox(res), 0, 0, 10, 10)


@pytest.mark.case("I-02")
def test_circle_and_arc(tmp_path: Path) -> None:
    d = new()
    d.modelspace().add_circle((20, 20), 5)
    res = run(d, tmp_path)
    approx(bbox(res), 15, 15, 25, 25, tol=0.02)
    d = new()
    d.modelspace().add_arc((0, 0), 10, 0, 90)
    approx(bbox(run(d, tmp_path)), 0, 0, 10, 10, tol=0.02)


@pytest.mark.case("I-02")
def test_spline(tmp_path: Path) -> None:
    d = new()
    d.modelspace().add_spline(fit_points=[(0, 0), (10, 10), (20, 0)])
    r = bbox(run(d, tmp_path))
    assert (r.x0, r.x1) == pytest.approx((0, 20), abs=0.01)
    assert r.y1 > 5


@pytest.mark.case("I-02")
def test_insert_block(tmp_path: Path) -> None:
    d = new()
    blk = d.blocks.new("B")
    blk.add_line((0, 0), (10, 0))
    blk.add_line((10, 0), (10, 10))
    d.modelspace().add_blockref("B", (100, 50), dxfattribs={"xscale": 2, "yscale": 2})
    approx(bbox(run(d, tmp_path)), 100, 50, 120, 70)


@pytest.mark.case("I-02")
def test_units_inches_and_unitless(tmp_path: Path) -> None:
    d = new(units=1)
    d.modelspace().add_line((0, 0), (1, 0))
    assert bbox(run(d, tmp_path)).x1 == pytest.approx(25.4)
    d = new(units=0)
    d.modelspace().add_line((0, 0), (1, 0))
    assert bbox(run(d, tmp_path)).x1 == pytest.approx(1.0)
    res = run(d, tmp_path, default_unit=Unit.IN)
    assert bbox(res).x1 == pytest.approx(25.4)
    assert any("unit" in w for w in res.warnings)


@pytest.mark.case("I-02")
def test_layers_by_colour_and_unsupported_warning(tmp_path: Path) -> None:
    d = new()
    msp = d.modelspace()
    msp.add_line((0, 0), (1, 0), dxfattribs={"color": 1})  # ACI 1 = red
    msp.add_line((0, 1), (1, 1), dxfattribs={"true_color": 0x0000FF})
    msp.add_text("hi")
    res = run(d, tmp_path)
    assert sorted(layer.color for layer in res.layers_created) == ["#0000ff", "#ff0000"]
    assert any("TEXT" in w for w in res.warnings)
