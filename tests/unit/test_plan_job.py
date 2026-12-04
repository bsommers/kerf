"""Unit tests for plan_job, apply_job_transforms and the estimate (J-01..J-08, X-05, K-04)."""

from __future__ import annotations

import math
from collections.abc import Iterator, Sequence
from datetime import UTC, datetime
from uuid import uuid4

import numpy as np
import pytest

from kerf.core.assets import AssetStore
from kerf.core.document import (
    CutSettings,
    Document,
    ImageShape,
    JobSettings,
    Layer,
    PathShape,
    RectShape,
    RotarySettings,
    Shape,
)
from kerf.core.geometry import Affine, Pt, Rect, rotate_deg, translate
from kerf.core.machine import MachineProfile
from kerf.plan import job as jobmod
from kerf.plan.ir import Move, PlanWarning, RasterRow, RasterRows, Toolpath
from kerf.plan.job import JobContext, JobPlan, apply_job_transforms, plan_job

NOW = datetime(2026, 1, 1, tzinfo=UTC)


def _machine(probed: dict[int, str] | None = None) -> MachineProfile:
    return MachineProfile(
        id="m", name="m", vendor="v", model="x", bed_w_mm=400, bed_h_mm=400, probed=probed
    )


def _layer(
    lid: str = "L1", mode: str = "line", output: bool = True, **kw: float | int | str | bool
) -> Layer:
    base: dict[str, float | int | str | bool] = {"speed_mm_min": 600.0, "power_max_pct": 50.0}
    base.update(kw)
    return Layer.model_validate(
        {
            "id": lid,
            "name": lid,
            "color": "#000000",
            "mode": mode,
            "output": output,
            "settings": base,
        }
    )


def _rect(lid: str, x: float, y: float, w: float, h: float) -> RectShape:
    return RectShape(id=uuid4(), layer_id=lid, w=w, h=h, transform=translate(x, y))


def _line(lid: str, d: str) -> PathShape:
    return PathShape(id=uuid4(), layer_id=lid, d=d)


def _doc(
    shapes: Sequence[Shape],
    layers: Sequence[Layer],
    job: JobSettings | None = None,
    rotary: RotarySettings | None = None,
) -> Document:
    return Document(
        id=uuid4(),
        name="t",
        shapes=list(shapes),
        layers=list(layers),
        job=job or JobSettings(),
        rotary=rotary,
        created_at=NOW,
        modified_at=NOW,
    )


def _rotary(scale: float = 2.0, invert: bool = False) -> RotarySettings:
    return RotarySettings(
        enabled=True,
        steps_per_rev=3200,
        roller_diameter_mm=20,
        object_diameter_mm=60,
        y_scale=scale,
        y_invert=invert,
    )


def _ctx(
    mode: str = "absolute",
    wpos: Pt | None = None,
    rotary: RotarySettings | None = None,
    machine: MachineProfile | None = None,
) -> JobContext:
    return JobContext(
        origin_mode=mode,  # type: ignore[arg-type]
        current_wpos=wpos,
        rotary=rotary,
        machine=machine,
    )


def _plan(doc: Document, machine: MachineProfile | None = None) -> JobPlan:
    return plan_job(doc, AssetStore(), machine or _machine())


def _moves(tp: Toolpath) -> list[Move]:
    assert not isinstance(tp.moves, RasterRows)
    return list(tp.moves)


def _rect_doc(job: JobSettings | None = None, rotary: RotarySettings | None = None) -> Document:
    return _doc([_rect("L1", 10, 20, 30, 40)], [_layer()], job, rotary)


# ------------------------------------------------------------------ plan_job


@pytest.mark.case("J-01")
def test_plan_job_basic_bounds() -> None:
    plan = _plan(_rect_doc())
    assert plan.bounds == Rect(10, 20, 40, 60)
    assert plan.travel_bounds == Rect(10, 20, 40, 60)
    assert plan.toolpaths[0].laser_on == "M4"
    assert plan.toolpaths[0].air is False


@pytest.mark.case("J-01")
def test_absolute_has_no_shift() -> None:
    doc = _rect_doc(JobSettings(origin_mode="absolute", anchor="mc"))
    out = apply_job_transforms(_plan(doc), doc, _ctx("absolute"))
    assert out.bounds == Rect(10, 20, 40, 60)


@pytest.mark.case("J-01")
@pytest.mark.parametrize(
    ("anchor", "pt"),
    [
        ("tl", (10, 60)),
        ("tc", (25, 60)),
        ("tr", (40, 60)),
        ("ml", (10, 40)),
        ("mc", (25, 40)),
        ("mr", (40, 40)),
        ("bl", (10, 20)),
        ("bc", (25, 20)),
        ("br", (40, 20)),
    ],
)
def test_user_origin_anchor_lands_at_zero(anchor: str, pt: tuple[float, float]) -> None:
    doc = _rect_doc(JobSettings(origin_mode="user_origin", anchor=anchor))  # type: ignore[arg-type]
    out = apply_job_transforms(_plan(doc), doc, _ctx("user_origin"))
    assert out.bounds == Rect(10 - pt[0], 20 - pt[1], 40 - pt[0], 60 - pt[1])
    assert out.travel_bounds == out.bounds


@pytest.mark.case("J-01")
def test_current_position_anchor_lands_at_wpos() -> None:
    doc = _rect_doc(JobSettings(origin_mode="current_position", anchor="bl"))
    out = apply_job_transforms(_plan(doc), doc, _ctx("current_position", Pt(100, 50)))
    assert out.bounds == Rect(100, 50, 130, 90)


@pytest.mark.case("J-01")
def test_current_position_requires_wpos() -> None:
    doc = _rect_doc(JobSettings(origin_mode="current_position"))
    with pytest.raises(ValueError, match="current_wpos"):
        apply_job_transforms(_plan(doc), doc, _ctx("current_position"))


@pytest.mark.case("J-03")
def test_registration_applied_and_bounds_follow() -> None:
    reg: Affine = rotate_deg(90)
    reg = (reg[0], reg[1], reg[2], reg[3], 100.0, 0.0)
    doc = _rect_doc(JobSettings(registration=reg))
    out = apply_job_transforms(_plan(doc), doc, _ctx("absolute"))
    # (x,y) -> (-y+100, x): rect 10..40 x 20..60 -> x 40..80, y 10..40
    assert out.bounds is not None
    b = out.bounds
    assert (b.x0, b.y0, b.x1, b.y1) == pytest.approx((40, 10, 80, 40))
    assert out.travel_bounds == out.bounds


@pytest.mark.case("K-04")
def test_registration_replaces_anchor_shift() -> None:
    reg = translate(5, 7)
    job = JobSettings(origin_mode="user_origin", anchor="bl", registration=reg)
    doc = _rect_doc(job)
    out = apply_job_transforms(_plan(doc), doc, _ctx("user_origin"))
    assert out.bounds == Rect(15, 27, 45, 67)  # no anchor shift stacked
    cp = _rect_doc(
        JobSettings(origin_mode="current_position", registration=reg)
    )  # wpos not needed when registered
    out2 = apply_job_transforms(_plan(cp), cp, _ctx("current_position"))
    assert out2.bounds == Rect(15, 27, 45, 67)


@pytest.mark.case("J-04")
def test_rotary_scales_y_only_burn_and_travel() -> None:
    doc = _rect_doc(rotary=_rotary(2.0))
    out = apply_job_transforms(_plan(doc), doc, _ctx(rotary=_rotary(2.0)))
    assert out.bounds == Rect(10, 40, 40, 120)
    assert out.travel_bounds == Rect(10, 40, 40, 120)
    for m in _moves(out.toolpaths[0]):
        assert m.x in (10, 40)


@pytest.mark.case("J-04")
def test_rotary_disabled_is_noop() -> None:
    r = _rotary(2.0).model_copy(update={"enabled": False})
    doc = _rect_doc()
    out = apply_job_transforms(_plan(doc), doc, _ctx(rotary=r))
    assert out.bounds == Rect(10, 20, 40, 60)
    assert not out.feed_clamped


@pytest.mark.case("X-05")
def test_rotary_y_invert_negates_y() -> None:
    r = _rotary(2.0, invert=True)
    doc = _rect_doc(rotary=r)
    out = apply_job_transforms(_plan(doc), doc, _ctx(rotary=r))
    assert out.bounds == Rect(10, -120, 40, -40)


@pytest.mark.case("J-08")
def test_rotary_feed_keeps_surface_speed() -> None:
    r = _rotary(2.0)
    doc = _doc([_line("L1", "M0 0 L10 0 L10 10 L20 20")], [_layer()], rotary=r)
    plan = _plan(doc)
    out = apply_job_transforms(plan, doc, _ctx(rotary=r))
    mv = _moves(out.toolpaths[0])
    feeds = [m.feed for m in mv if m.feed is not None]
    # X move: unchanged; Y move: 2x; diagonal (10,10)->(10,20 cmd): |cmd|/|surf|
    assert feeds[0] == pytest.approx(600)
    assert feeds[1] == pytest.approx(1200)
    assert feeds[2] == pytest.approx(600 * math.hypot(10, 20) / math.hypot(10, 10))
    assert not out.feed_clamped


@pytest.mark.case("J-08")
def test_rotary_feed_clamped_and_recorded() -> None:
    r = _rotary(2.0)
    doc = _doc([_line("L1", "M0 0 L0 10")], [_layer(speed_mm_min=3000)], rotary=r)
    mach = _machine({110: "10000", 111: "4000"})
    out = apply_job_transforms(plan_job(doc, AssetStore(), mach), doc, _ctx(rotary=r, machine=mach))
    feeds = [m.feed for m in _moves(out.toolpaths[0]) if m.feed is not None]
    assert feeds == [pytest.approx(4000)]
    assert out.feed_clamped


@pytest.mark.case("J-08")
def test_rotary_feed_not_clamped_when_within_limit() -> None:
    r = _rotary(2.0)
    doc = _doc([_line("L1", "M0 0 L0 10")], [_layer()], rotary=r)
    mach = _machine({110: "10000", 111: "4000"})
    out = apply_job_transforms(plan_job(doc, AssetStore(), mach), doc, _ctx(rotary=r, machine=mach))
    assert not out.feed_clamped


@pytest.mark.case("J-08")
def test_rotary_image_rows_mapped_not_expanded(monkeypatch: pytest.MonkeyPatch) -> None:
    calls = {"n": 0}

    def rows() -> Iterator[RasterRow]:
        calls["n"] += 1
        yield RasterRow(5.0, np.array([0.0]), np.array([10.0]), np.array([0.5]))

    rr = RasterRows(rows, 1000.0, 2.0)
    tp = Toolpath("I", "image", "M4", False, rr)
    plan = JobPlan((tp,), None, None, 0.0, ())
    doc = _rect_doc(rotary=_rotary(3.0))
    out = apply_job_transforms(plan, doc, _ctx(rotary=_rotary(3.0)))
    got = out.toolpaths[0].moves
    assert isinstance(got, RasterRows)
    assert got.feed == 1000.0
    assert out.bounds == Rect(0, 15, 10, 15)
    assert out.travel_bounds == Rect(-2, 15, 12, 15)


# ------------------------------------------------------------ planning logic


@pytest.mark.case("J-06")
def test_plan_job_deterministic() -> None:
    doc = _doc(
        [_rect("A", 0, 0, 10, 10), _rect("B", 20, 0, 5, 5), _line("A", "M0 0 L5 5")],
        [_layer("A"), _layer("B")],
    )
    a, b = _plan(doc), _plan(doc)
    assert a == b
    shuffled = doc.model_copy(deep=True)
    shuffled.layers[0].settings = CutSettings.model_validate(
        dict(reversed(list(shuffled.layers[0].settings.model_dump().items())))
    )
    assert _plan(shuffled) == a


def test_layer_order_and_output_flag() -> None:
    doc = _doc(
        [_rect("A", 0, 0, 10, 10), _rect("B", 0, 0, 5, 5), _rect("C", 0, 0, 2, 2)],
        [_layer("B"), _layer("A", output=False), _layer("C")],
    )
    plan = _plan(doc)
    assert [t.layer_id for t in plan.toolpaths] == ["B", "C"]


def test_passes_expand_line_and_air_and_laser_on() -> None:
    doc = _doc(
        [_line("A", "M0 0 L10 0")],
        [_layer("A", passes=3, air_assist=True, laser_on="M3")],
    )
    tp = _plan(doc).toolpaths[0]
    assert tp.air is True
    assert tp.laser_on == "M3"
    assert sum(1 for m in _moves(tp) if m.power > 0) == 3


def test_empty_layer_warning() -> None:
    doc = _doc([_rect("B", 0, 0, 5, 5)], [_layer("A"), _layer("B")])
    plan = _plan(doc)
    assert [t.layer_id for t in plan.toolpaths] == ["B"]
    assert [(w.code) for w in plan.warnings] == ["EMPTY_LAYER"]


def test_planner_warnings_are_propagated() -> None:
    doc = _doc([_rect("A", 0, 0, 1, 1)], [_layer("A", kerf_offset_mm=-2.0)])
    plan = _plan(doc)
    assert any(w.code != "EMPTY_LAYER" for w in plan.warnings)
    assert any(w.code == "EMPTY_LAYER" for w in plan.warnings)


def test_fill_layer_dispatch_groups_and_passes(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: dict[str, int] = {}

    def fake_fill(
        groups: Sequence[Sequence[object]], st: CutSettings
    ) -> tuple[list[Move], list[PlanWarning]]:
        seen["groups"] = len(groups)
        return [Move(0, 0, 0.0, None), Move(5, 0, 0.5, 600.0)], [
            PlanWarning("OPEN_PATH_FILL", "x", None)
        ]

    monkeypatch.setattr(jobmod, "_run_fill", fake_fill)
    doc = _doc(
        [_rect("F", 0, 0, 5, 5), _rect("F", 10, 0, 5, 5)],
        [_layer("F", mode="fill", passes=2)],
    )
    plan = _plan(doc)
    assert seen["groups"] == 2
    assert plan.toolpaths[0].mode == "fill"
    assert len(_moves(plan.toolpaths[0])) == 4
    assert [w.code for w in plan.warnings] == ["OPEN_PATH_FILL"]


def _fake_raster(burn: bool) -> RasterRows:
    def rows() -> Iterator[RasterRow]:
        if burn:
            yield RasterRow(0.0, np.array([0.0]), np.array([4.0]), np.array([0.5]))
        else:
            yield RasterRow(0.0, np.array([]), np.array([]), np.array([]))

    return RasterRows(rows, 1000.0, 1.0)


def test_image_layer_dispatch(monkeypatch: pytest.MonkeyPatch) -> None:
    assets = AssetStore()
    import io

    from PIL import Image

    buf = io.BytesIO()
    Image.new("L", (2, 2), 0).save(buf, format="PNG")
    sha = assets.put(buf.getvalue())
    img_shape = ImageShape(
        id=uuid4(), layer_id="I", asset=sha, w_mm=4, h_mm=4, transform=translate(3, 3)
    )
    got: dict[str, object] = {}

    def fake_raster(
        img: np.ndarray, placement: Affine, w: float, h: float, st: CutSettings
    ) -> RasterRows:
        got.update(shape=img.shape, placement=placement, w=w, h=h)
        return _fake_raster(True)

    monkeypatch.setattr(jobmod, "_run_raster", fake_raster)
    doc = _doc([img_shape], [_layer("I", mode="image", passes=2)])
    plan = plan_job(doc, assets, _machine())
    assert got["shape"] == (2, 2)
    assert got["placement"] == translate(3, 3)
    assert len(plan.toolpaths) == 2
    assert all(isinstance(t.moves, RasterRows) for t in plan.toolpaths)
    assert plan.bounds == Rect(0, 0, 4, 0)
    assert plan.travel_bounds == Rect(-1, 0, 5, 0)
    assert plan.est_seconds > 0


def test_image_layer_empty_warning(monkeypatch: pytest.MonkeyPatch) -> None:
    assets = AssetStore()
    import io

    from PIL import Image

    buf = io.BytesIO()
    Image.new("L", (2, 2), 255).save(buf, format="PNG")
    sha = assets.put(buf.getvalue())
    shp = ImageShape(id=uuid4(), layer_id="I", asset=sha, w_mm=4, h_mm=4)
    monkeypatch.setattr(jobmod, "_run_raster", lambda *a: _fake_raster(False))
    plan = plan_job(_doc([shp], [_layer("I", mode="image")]), assets, _machine())
    assert plan.toolpaths == ()
    assert [(w.code, w.shape_id) for w in plan.warnings] == [("EMPTY_LAYER", shp.id)]


# ------------------------------------------------------------------ estimate


@pytest.mark.case("J-05")
def test_estimate_100mm_at_600() -> None:
    doc = _doc([_line("A", "M0 0 L100 0")], [_layer("A")])
    assert _plan(doc).est_seconds == pytest.approx(10.0, rel=0.05)


@pytest.mark.case("J-05")
def test_estimate_with_accel_within_5pct() -> None:
    doc = _doc([_line("A", "M0 0 L100 0")], [_layer("A")])
    mach = _machine({120: "500", 121: "500", 110: "6000", 111: "6000"})
    est = plan_job(doc, AssetStore(), mach).est_seconds
    assert 10.0 <= est <= 10.5


@pytest.mark.case("J-05")
def test_estimate_recomputed_after_rotary() -> None:
    r = _rotary(2.0)
    doc = _doc([_line("A", "M0 0 L0 100")], [_layer("A")], rotary=r)
    plan = _plan(doc)
    out = apply_job_transforms(plan, doc, _ctx(rotary=r))
    # distance doubles, feed doubles -> same time
    assert out.est_seconds == pytest.approx(plan.est_seconds, rel=1e-6)


@pytest.mark.case("J-05")
def test_estimate_rapid_uses_default_or_profile() -> None:
    from kerf.plan.estimate import DEFAULT_RAPID_MM_MIN, estimate_seconds

    tp = Toolpath("A", "line", "M4", False, [Move(300, 0, 0.0, None)])
    assert estimate_seconds([tp], _machine()) == pytest.approx(300 / (DEFAULT_RAPID_MM_MIN / 60))
    fast = _machine({110: "30000", 111: "30000"})
    assert estimate_seconds([tp], fast) == pytest.approx(300 / 500)
