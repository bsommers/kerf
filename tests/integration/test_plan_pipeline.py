"""plan_job end to end with the real line, fill and raster planners (Tasks 5-8)."""

from __future__ import annotations

from importlib import resources

import pytest

from kerf.core.assets import AssetStore
from kerf.core.document import CutSettings, Document, ImageShape, Layer, RectShape
from kerf.core.machine import MachineProfile
from kerf.plan.ir import RasterRows
from kerf.plan.job import JobContext, apply_job_transforms, plan_job
from tests.support.projects import make_doc, png_bytes, uid


def _machine() -> MachineProfile:
    data = resources.files("kerf.data").joinpath("machines/atomstack-a5.json").read_text()
    return MachineProfile.model_validate_json(data)


def _doc(store: AssetStore) -> Document:
    sha = store.put(png_bytes((20, 10), color=0))
    st = CutSettings(speed_mm_min=1000, power_max_pct=50, passes=2, line_interval_mm=0.5)
    base = make_doc()
    return base.model_copy(
        update={
            "shapes": [
                RectShape(id=uid(1), layer_id="cut", w=10, h=5),
                RectShape(id=uid(2), layer_id="fill", w=10, h=5, transform=(1, 0, 0, 1, 20, 0)),
                ImageShape(
                    id=uid(3),
                    layer_id="img",
                    asset=sha,
                    w_mm=4,
                    h_mm=2,
                    transform=(1, 0, 0, 1, 40, 0),
                ),
            ],
            "layers": [
                Layer(id="fill", name="f", color="#0000ff", mode="fill", settings=st),
                Layer(id="img", name="i", color="#000000", mode="image", settings=st),
                Layer(id="cut", name="c", color="#ff0000", mode="line", settings=st),
            ],
        }
    )


@pytest.mark.case("J-03")
def test_all_three_modes_plan_with_real_planners() -> None:
    store = AssetStore()
    doc = _doc(store)
    plan = plan_job(doc, store, _machine())
    modes = [tp.mode for tp in plan.toolpaths]
    assert modes == ["fill", "image", "image", "line"]  # vector passes stay in one toolpath
    fill = plan.toolpaths[0].moves
    assert not isinstance(fill, RasterRows)
    assert sum(1 for m in fill if m.power > 0) == 2 * 10  # 2 passes x (5 mm / 0.5 mm), not doubled
    img = plan.toolpaths[1].moves
    assert isinstance(img, RasterRows)
    assert sum(1 for _ in img) == 4  # 2 mm / 0.5 mm rows, all black
    assert plan.bounds is not None
    assert plan.bounds.x1 == pytest.approx(44.0, abs=0.5)
    assert plan.est_seconds > 0
    assert not plan.warnings


def test_user_origin_shift_moves_raster_too() -> None:
    store = AssetStore()
    doc = _doc(store)
    doc = doc.model_copy(
        update={"job": doc.job.model_copy(update={"origin_mode": "user_origin", "anchor": "tr"})}
    )
    plan = apply_job_transforms(
        plan_job(doc, store, _machine()), doc, JobContext("user_origin", None, None)
    )
    assert plan.bounds is not None
    assert plan.bounds.x1 == pytest.approx(0.0, abs=1e-6)
    assert plan.bounds.y1 == pytest.approx(0.0, abs=1e-6)
    img = plan.toolpaths[1].moves
    assert isinstance(img, RasterRows)
    rb = img.burn_bounds()
    assert rb is not None
    assert rb.x1 <= 1e-6
