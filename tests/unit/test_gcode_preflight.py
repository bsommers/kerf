"""Preflight: E-09, E-10, E-11, J-02, J-07, K-05, X-03 (A2, A3, A4, A6, A10, A13)."""

from __future__ import annotations

import math
from dataclasses import replace
from typing import Any

import pytest

from kerf.core.assets import AssetStore
from kerf.core.document import (
    Document,
    JobSettings,
    Layer,
    PathShape,
    RectShape,
    RotarySettings,
)
from kerf.core.geometry import Pt, Rect, translate
from kerf.core.machine import Fixture, MachineProfile
from kerf.gcode.preflight import LiveMachineFacts, PreflightIssue, preflight
from kerf.grbl.protocol import MachineState
from kerf.plan.ir import Move, Toolpath
from kerf.plan.job import JobContext, JobPlan, apply_job_transforms, plan_job
from tests.support.projects import T0, uid


def machine(**kw: Any) -> MachineProfile:
    base: dict[str, Any] = {
        "id": "m",
        "name": "m",
        "vendor": "v",
        "model": "x",
        "bed_w_mm": 400,
        "bed_h_mm": 300,
    }
    return MachineProfile(**{**base, **kw})


def layer(**settings: Any) -> Layer:
    st = {"speed_mm_min": 600.0, "power_max_pct": 50.0, **settings}
    return Layer.model_validate(
        {"id": "L", "name": "L", "color": "#000000", "mode": "line", "settings": st}
    )


def doc_of(
    shapes: list[Any] | None = None,
    lyr: Layer | None = None,
    job: JobSettings | None = None,
    rotary: RotarySettings | None = None,
) -> Document:
    return Document(
        id=uid(1),
        name="d",
        shapes=shapes if shapes is not None else [rect(10, 10, 20, 20)],
        layers=[lyr or layer()],
        job=job or JobSettings(),
        rotary=rotary,
        created_at=T0,
        modified_at=T0,
    )


def rect(x: float, y: float, w: float, h: float) -> RectShape:
    return RectShape(id=uid(2), layer_id="L", w=w, h=h, transform=translate(x, y))


def live(**kw: Any) -> LiveMachineFacts:
    base: dict[str, Any] = {
        "settings": {22: "0", 30: "1000", 32: "1"},
        "state": MachineState.IDLE,
        "wpos": Pt(0, 0),
        "safety_ack": True,
        "origin_confirmed": True,
    }
    return LiveMachineFacts(**{**base, **kw})


def run(
    doc: Document | None = None,
    ctx: JobContext | None = None,
    m: MachineProfile | None = None,
    fixture: Fixture | None = None,
    lv: LiveMachineFacts | None = None,
    plan: JobPlan | None = None,
) -> list[PreflightIssue]:
    d = doc or doc_of()
    mach = m or machine()
    c = ctx or JobContext("absolute", None, None, mach)
    p = plan or apply_job_transforms(plan_job(d, AssetStore(), mach), d, c)
    return preflight(p, d, c, mach, fixture, lv or live())


def codes(issues: list[PreflightIssue], severity: str | None = None) -> list[str]:
    return [i.code for i in issues if severity in (None, i.severity)]


@pytest.mark.case("E-09")
def test_clean_job_has_no_issues() -> None:
    assert run() == []


@pytest.mark.case("E-09")
@pytest.mark.parametrize(
    ("kwargs", "code"),
    [
        ({"lv": live(settings={22: "0", 30: "1000", 32: "0"})}, "LASER_MODE_OFF"),
        ({"lv": live(settings={22: "0", 30: "1000"})}, "LASER_MODE_OFF"),
        ({"lv": live(settings={22: "0", 30: "255", 32: "1"})}, "S_MAX_MISMATCH"),
        ({"lv": live(state=MachineState.ALARM)}, "ALARM_STATE"),
        ({"lv": live(state=MachineState.RUN)}, "NOT_IDLE"),
        ({"lv": live(safety_ack=False)}, "NO_SAFETY_ACK"),
    ],
)
def test_block_codes(kwargs: dict[str, Any], code: str) -> None:
    issues = run(**kwargs)
    assert codes(issues, "block") == [code]


@pytest.mark.case("E-09")
def test_alarm_is_not_also_not_idle() -> None:
    assert codes(run(lv=live(state=MachineState.ALARM))) == ["ALARM_STATE"]


@pytest.mark.case("E-09")
def test_air_manual_reminder_and_constant_power() -> None:
    d = doc_of(lyr=layer(air_assist=True, laser_on="M3"))
    issues = run(doc=d)
    assert codes(issues) == ["CONSTANT_POWER", "AIR_MANUAL_REMINDER"]
    assert {i.severity for i in issues} == {"warn"}
    # with an air profile the reminder goes away
    assert codes(run(doc=d, m=machine(air="M8"))) == ["CONSTANT_POWER"]


@pytest.mark.case("E-09")
def test_unverified_recipe() -> None:
    d = doc_of(lyr=layer().model_copy(update={"material_recipe_id": 7}))
    asked: list[int] = []

    def verified(i: int) -> bool:
        asked.append(i)
        return False

    assert codes(run(doc=d, lv=live(recipe_verified=verified))) == ["UNVERIFIED_RECIPE"]
    assert asked == [7]
    assert codes(run(doc=d, lv=live(recipe_verified=lambda _i: True))) == []
    assert codes(run(doc=d)) == []  # no lookup supplied: nothing to say


@pytest.mark.case("E-09")
def test_fixture_outside() -> None:
    fx = Fixture(id="f", name="f", w_mm=50, h_mm=50, x_mm=0, y_mm=0, height_mm=1)
    assert codes(run(fixture=fx)) == []
    far = doc_of([rect(60, 10, 20, 20)])
    assert codes(run(doc=far, fixture=fx)) == ["FIXTURE_OUTSIDE"]
    assert codes(run(doc=far)) == []


@pytest.mark.case("E-09")
def test_feed_clamped_warn() -> None:
    d = doc_of()
    m = machine()
    plan = plan_job(d, AssetStore(), m)
    plan = replace(plan, feed_clamped=True)
    assert codes(run(doc=d, plan=plan)) == ["FEED_CLAMPED"]


@pytest.mark.case("J-02")
def test_current_position_without_wpos_blocks() -> None:
    m = machine()
    d = doc_of(job=JobSettings(origin_mode="current_position"))
    plan = plan_job(d, AssetStore(), m)
    ctx = JobContext("current_position", None, None, m)
    issues = preflight(plan, d, ctx, m, None, live())
    assert codes(issues, "block") == ["CURRENT_POS_UNKNOWN"]
    ok = JobContext("current_position", Pt(5, 5), None, m)
    p2 = apply_job_transforms(plan, d, ok)
    assert "CURRENT_POS_UNKNOWN" not in codes(preflight(p2, d, ok, m, None, live()))


@pytest.mark.case("J-07")
@pytest.mark.case("E-10")
def test_out_of_bed_uses_travel_bounds() -> None:
    d = doc_of([rect(390, 10, 20, 20)])
    issues = run(doc=d)
    assert codes(issues, "block") == ["OUT_OF_BED"]
    # burn bounds inside the bed but overscan travel outside still blocks
    plan = JobPlan(
        (Toolpath("L", "line", "M4", False, [Move(1, 1, 0.5, 100)]),),
        Rect(1, 1, 399, 10),
        Rect(-2.5, 1, 402.5, 10),
        1.0,
        (),
    )
    assert codes(run(plan=plan), "block") == ["OUT_OF_BED"]
    neg = replace(plan, travel_bounds=Rect(-0.5, 1, 100, 10))
    assert codes(run(plan=neg), "block") == ["OUT_OF_BED"]
    edge = replace(plan, travel_bounds=Rect(0, 0, 400, 300))
    assert codes(run(plan=edge)) == []


@pytest.mark.case("E-10")
def test_bounds_unverified_without_origin_confirmation() -> None:
    issues = run(lv=live(origin_confirmed=False))
    assert [(i.code, i.severity) for i in issues] == [("BOUNDS_UNVERIFIED", "warn")]
    homed = machine(has_homing=True)
    assert codes(run(m=homed, lv=live(origin_confirmed=False))) == []


@pytest.mark.case("K-05")
def test_registration_stale_when_wco_changed() -> None:
    job = JobSettings(registration=(1, 0, 0, 1, 5, 5), registration_wco=(10.0, 20.0))
    d = doc_of(job=job)
    stale = run(doc=d, lv=live(wco=Pt(10.0, 20.5)))
    assert codes(stale, "block") == ["REGISTRATION_STALE"]
    assert codes(run(doc=d, lv=live(wco=Pt(10.0, 20.0)))) == []
    assert codes(run(doc=doc_of(), lv=live(wco=Pt(1, 1)))) == []  # no registration


def _rotary(obj_d: float = 50.0, y_scale: float = 1.0) -> RotarySettings:
    return RotarySettings(
        enabled=True,
        steps_per_rev=1600,
        roller_diameter_mm=20,
        object_diameter_mm=obj_d,
        y_scale=y_scale,
    )


@pytest.mark.case("X-03")
def test_rotary_homing_enabled_blocks() -> None:
    rot = _rotary()
    m = machine()
    d = doc_of(rotary=rot)
    ctx = JobContext("absolute", None, rot, m)
    issues = run(doc=d, ctx=ctx, lv=live(settings={22: "1", 30: "1000", 32: "1"}))
    assert codes(issues, "block") == ["ROTARY_HOMING_ENABLED"]
    assert run(doc=d, ctx=ctx) == []
    # homing on is fine without rotary
    assert "ROTARY_HOMING_ENABLED" not in codes(
        run(lv=live(settings={22: "1", 30: "1000", 32: "1"}))
    )


@pytest.mark.case("X-03")
def test_over_circumference_warns() -> None:
    rot = _rotary(obj_d=50.0, y_scale=2.0)  # circumference 157.08 mm
    m = machine(bed_h_mm=100)  # commanded Y exceeds the bed: ignored for rotary
    tall = doc_of([PathShape(id=uid(3), layer_id="L", d="M0 0 L10 0 L10 200")], rotary=rot)
    ctx = JobContext("absolute", None, rot, m)
    issues = run(doc=tall, ctx=ctx, m=m)
    assert codes(issues) == ["OVER_CIRCUMFERENCE"]
    assert issues[0].severity == "warn"
    fits = doc_of([PathShape(id=uid(3), layer_id="L", d="M0 0 L10 0 L10 150")], rotary=rot)
    assert run(doc=fits, ctx=ctx, m=m) == []
    assert math.pi * 50 > 150


@pytest.mark.case("E-11")
def test_bandwidth_warns_when_stream_exceeds_80_percent() -> None:
    moves = [Move(0, 0, 0, None)] + [
        Move(float(i % 50) * 0.01, float(i % 7) * 0.01, 0.5, 6000.0) for i in range(1, 3000)
    ]
    tp = Toolpath("L", "line", "M4", False, moves)
    box = Rect(0, 0, 1, 1)
    fast = JobPlan((tp,), box, box, 1.0, ())  # ~60 kB in 1 s vs 11.5 kB/s
    assert codes(run(plan=fast)) == ["BANDWIDTH"]
    slow = replace(fast, est_seconds=600.0)
    assert codes(run(plan=slow)) == []
    # a faster link absorbs the same job
    assert codes(run(plan=fast, m=machine(baud=921600))) == []


def test_issue_is_frozen_dataclass() -> None:
    i = PreflightIssue("X", "warn", "m")
    with pytest.raises(AttributeError):
        i.code = "Y"  # type: ignore[misc]
