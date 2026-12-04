"""G-code parser: E-07 and X-06 (A11)."""

from __future__ import annotations

import pytest

from kerf.core.assets import AssetStore
from kerf.core.document import Document, JobSettings, Layer, PathShape, RotarySettings
from kerf.core.errors import GcodeParseError
from kerf.core.machine import MachineProfile
from kerf.gcode.emit import EmitOptions, emit_gcode
from kerf.gcode.parse import parse_gcode
from kerf.plan.ir import Move, RasterRows
from kerf.plan.job import JobContext, apply_job_transforms, plan_job
from tests.support.projects import T0, uid


def parse(text: str, **kw: float) -> list[Move]:
    return list(parse_gcode(text.splitlines(), **kw))  # type: ignore[arg-type]


@pytest.mark.case("E-07")
@pytest.mark.parametrize(
    ("text", "line_no"),
    [
        ("G21\nG90\nG2 X1 Y1 I1 J0", 3),
        ("G21\nG3 X1 Y1 I1 J0 F100", 2),
        ("G20", 1),
        ("G21\n\n; hi\nG28", 4),
        ("G21\nQ5 X1", 2),
        ("hello world", 1),
        ("G1 X1 Y1", 1),  # G1 before any F
        ("G1 Xabc F100", 1),
        ("M5 S0\nG1 X1 F-5", 2),
        ("M6", 1),
        ("G0 Z5", 1),
        ("G0 X1 Y1\nG1 X2 F100 $", 2),
    ],
)
def test_rejects_unsupported(text: str, line_no: int) -> None:
    with pytest.raises(GcodeParseError) as ei:
        parse(text)
    assert ei.value.line_no == line_no


@pytest.mark.case("E-07")
def test_comments_blank_and_case_ignored() -> None:
    text = (
        "; header\n(paren comment) G21 ; trailing\n\ng90\nm4 s0\n"
        "G0 X1 (mid) Y2\n  \nG1 x3 y4 f600 s500\n"
    )
    got = parse(text)
    assert got == [Move(1.0, 2.0, 0.0, None), Move(3.0, 4.0, 0.5, 600.0)]


@pytest.mark.case("E-07")
def test_laser_state_and_modal_words() -> None:
    text = (
        "G21\nG90\nM5 S0\nG1 X1 F100 S800\nM4 S0\nG1 X2 S400\nG1 X3\nM5 S0\n"
        "G1 X4 S900\nM8\nM9\nM7\n"
    )
    got = parse(text, s_max=1000)
    assert [(m.x, m.power, m.feed) for m in got] == [
        (1.0, 0.0, 100.0),  # laser off: no power even with S
        (2.0, 0.4, 100.0),
        (3.0, 0.4, 100.0),
        (4.0, 0.0, 100.0),
    ]


@pytest.mark.case("E-07")
def test_relative_mode_and_missing_axes() -> None:
    got = parse("G90\nG0 X10 Y10\nG91\nG0 X5\nG0 Y-2\nG90\nG0 X0")
    assert [(m.x, m.y) for m in got] == [(10, 10), (15, 10), (15, 8), (0, 8)]


@pytest.mark.case("E-07")
def test_y_scale_divides_y_only() -> None:
    got = parse("G0 X10 Y20\nG1 X10 Y40 F100", y_scale=2.0)
    assert [(m.x, m.y) for m in got] == [(10, 10), (10, 20)]
    neg = parse("G0 X1 Y-20", y_scale=-2.0)
    assert neg[0].y == 10


def test_s_max_scales_power() -> None:
    got = parse("M4 S0\nG1 X1 F10 S255", s_max=255)
    assert got[0].power == 1.0


@pytest.mark.case("X-06")
def test_rotary_round_trip_equals_surface_moves() -> None:
    machine = MachineProfile(id="m", name="m", vendor="v", model="x", bed_w_mm=400, bed_h_mm=400)
    rot = RotarySettings(
        enabled=True,
        steps_per_rev=1600,
        roller_diameter_mm=20,
        object_diameter_mm=60,
        y_scale=1.37,
    )
    layer = Layer.model_validate(
        {
            "id": "L",
            "name": "L",
            "color": "#000000",
            "mode": "line",
            "settings": {"speed_mm_min": 800.0, "power_max_pct": 40.0},
        }
    )
    doc = Document(
        id=uid(1),
        name="r",
        shapes=[PathShape(id=uid(2), layer_id="L", d="M5 5 L25 5 L25 30 L5 30 Z")],
        layers=[layer],
        job=JobSettings(),
        rotary=rot,
        created_at=T0,
        modified_at=T0,
    )
    surface = plan_job(doc, AssetStore(), machine)
    ctx = JobContext("absolute", None, rot, machine)
    scaled = apply_job_transforms(surface, doc, ctx)
    lines = list(emit_gcode(scaled, EmitOptions(s_max=1000, air="manual")))
    back = list(parse_gcode(lines, y_scale=rot.y_scale))
    want: list[Move] = []
    for tp in surface.toolpaths:
        assert not isinstance(tp.moves, RasterRows)
        for m in tp.moves:
            if not want or (want[-1].x, want[-1].y) != (m.x, m.y):
                want.append(m)
    assert len(back) == len(want)
    for a, b in zip(want, back, strict=True):
        assert (b.x, b.y) == pytest.approx((a.x, a.y), abs=2e-3)
