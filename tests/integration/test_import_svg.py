"""SVG import (I-01)."""

from __future__ import annotations

from pathlib import Path

import pytest

from kerf.core.assets import AssetStore
from kerf.core.document import CutSettings, Document, Layer
from kerf.core.errors import ImportFileError
from kerf.core.geometry import Rect, bounds
from kerf.core.units import Unit
from kerf.importers import ImportResult, import_file
from kerf.plan.shapes import shape_to_polylines
from tests.support.projects import make_doc

FIXTURES = Path(__file__).resolve().parent.parent / "fixtures" / "import"
NS = 'xmlns="http://www.w3.org/2000/svg" xmlns:xlink="http://www.w3.org/1999/xlink"'


def write(tmp_path: Path, body: str, attrs: str = "", name: str = "t.svg") -> Path:
    p = tmp_path / name
    p.write_text(f"<svg {NS} {attrs}>{body}</svg>", encoding="utf-8")
    return p


def run(p: Path, doc: Document | None = None, **kw: Unit) -> ImportResult:
    return import_file(p, doc or make_doc(), AssetStore(), **kw)


def bbox(res: ImportResult) -> Rect:
    polys = [pl for s in res.shapes for pl in shape_to_polylines(s)]
    r = bounds(polys)
    assert r is not None
    return r


def approx_rect(r: Rect, x0: float, y0: float, x1: float, y1: float) -> None:
    assert (r.x0, r.y0, r.x1, r.y1) == pytest.approx((x0, y0, x1, y1), abs=0.01)


SQUARE = '<path d="M0 0 H{n} V{n} H0 Z" stroke="#ff0000" fill="none"/>'


@pytest.mark.case("I-01")
def test_units_mm(tmp_path: Path) -> None:
    p = write(tmp_path, SQUARE.format(n=10), 'width="100mm" height="100mm" viewBox="0 0 100 100"')
    approx_rect(bbox(run(p)), 0, 90, 10, 100)


@pytest.mark.case("I-01")
def test_units_px_96dpi(tmp_path: Path) -> None:
    p = write(tmp_path, SQUARE.format(n=96), 'width="200" height="200"')
    approx_rect(bbox(run(p)), 0, 200 * 25.4 / 96 - 25.4, 25.4, 200 * 25.4 / 96)


@pytest.mark.case("I-01")
def test_units_no_size(tmp_path: Path) -> None:
    approx_rect(bbox(run(write(tmp_path, SQUARE.format(n=96)))), 0, 0, 25.4, 25.4)


@pytest.mark.case("I-01")
def test_units_inches(tmp_path: Path) -> None:
    p = write(tmp_path, SQUARE.format(n=1), 'width="2in" height="2in" viewBox="0 0 2 2"')
    approx_rect(bbox(run(p)), 0, 25.4, 25.4, 50.8)


@pytest.mark.case("I-01")
def test_viewbox_scaling(tmp_path: Path) -> None:
    p = write(tmp_path, SQUARE.format(n=100), 'width="50mm" height="50mm" viewBox="0 0 100 100"')
    approx_rect(bbox(run(p)), 0, 0, 50, 50)


@pytest.mark.case("I-01")
def test_transform_group_use_and_colors() -> None:
    doc = make_doc()  # has layer L1 colour #00ff00
    res = import_file(FIXTURES / "sample.svg", doc, AssetStore())
    assert len(res.shapes) == 2
    approx_rect(bbox(res), 5, 35, 45, 45)
    assert [layer.color for layer in res.layers_created] == ["#ff0000", "#0000ff"]
    assert all(layer.mode == "line" for layer in res.layers_created)
    ids = {layer.id for layer in res.layers_created}
    assert ids.isdisjoint({"L1"})
    assert len(ids) == 2
    assert {s.layer_id for s in res.shapes} == ids
    assert len(doc.layers) == 1  # not mutated
    assert len(doc.shapes) == 5


@pytest.mark.case("I-01")
def test_reuses_matching_layer(tmp_path: Path) -> None:
    doc = make_doc()
    doc.layers.append(
        Layer(
            id="cut",
            name="cut",
            color="#FF0000",
            mode="line",
            settings=CutSettings(speed_mm_min=300, power_max_pct=90),
        )
    )
    res = run(write(tmp_path, SQUARE.format(n=5)), doc)
    assert res.layers_created == []
    assert res.shapes[0].layer_id == "cut"


@pytest.mark.case("I-01")
def test_fill_colour_and_basic_shapes(tmp_path: Path) -> None:
    body = '<rect width="10" height="5" fill="#00ff00"/><circle cx="50" cy="50" r="5"/>'
    res = run(write(tmp_path, body, 'width="100mm" height="100mm" viewBox="0 0 100 100"'))
    assert len(res.shapes) == 2
    assert res.shapes[0].layer_id == "L1"  # fill #00ff00 matches existing layer
    assert [layer.color for layer in res.layers_created] == ["#000000"]  # default fill


@pytest.mark.case("I-01")
def test_raster_image_ignored_with_warning(tmp_path: Path) -> None:
    body = SQUARE.format(n=5) + '<image href="data:image/png;base64,AAAA" width="5" height="5"/>'
    res = run(write(tmp_path, body))
    assert len(res.shapes) == 1
    assert any("image" in w for w in res.warnings)


@pytest.mark.case("I-01")
def test_determinism(tmp_path: Path) -> None:
    p = write(tmp_path, SQUARE.format(n=5))
    a, b = run(p), run(p)
    assert [s.id for s in a.shapes] == [s.id for s in b.shapes]
    assert a.layers_created == b.layers_created


@pytest.mark.case("I-01")
def test_unknown_extension_and_missing(tmp_path: Path) -> None:
    f = tmp_path / "x.txt"
    f.write_text("hi")
    with pytest.raises(ImportFileError):
        run(f)
    with pytest.raises(ImportFileError):
        run(tmp_path / "nope.svg")
    bad = tmp_path / "bad.svg"
    bad.write_text("<svg")
    with pytest.raises(ImportFileError):
        run(bad)


@pytest.mark.case("I-01")
def test_y_flipped_about_document_height(tmp_path: Path) -> None:
    attrs = 'width="100mm" height="50mm" viewBox="0 0 100 50"'
    near_top = '<path d="M10 1 H20 V3 H10 Z" stroke="#ff0000" fill="none"/>'
    approx_rect(bbox(run(write(tmp_path, near_top, attrs))), 10, 47, 20, 49)


@pytest.mark.case("I-01")
def test_asymmetric_l_keeps_orientation(tmp_path: Path) -> None:
    attrs = 'width="100mm" height="50mm" viewBox="0 0 100 50"'
    # "L": tall stem on the left at x 10..14, foot along the bottom (svg y 40..44)
    body = '<path d="M10 10 H14 V40 H30 V44 H10 Z" stroke="#ff0000" fill="none"/>'
    res = run(write(tmp_path, body, attrs))
    pts = [p for s in res.shapes for pl in shape_to_polylines(s) for p in pl.pts]
    stem_top = max(p.y for p in pts)
    assert stem_top == pytest.approx(40, abs=0.01)  # svg y=10 -> 50-10
    assert min(p.y for p in pts) == pytest.approx(6, abs=0.01)
    foot_right = [p for p in pts if p.x > 20]
    assert all(p.y < 15 for p in foot_right)  # foot is at the bottom, not the top


@pytest.mark.case("I-01")
def test_flip_without_size_uses_content_bounds(tmp_path: Path) -> None:
    body = '<path d="M0 0 H96 V48 H0 Z" stroke="#ff0000" fill="none"/>'
    r = bbox(run(write(tmp_path, body)))
    approx_rect(r, 0, 0, 25.4, 12.7)
