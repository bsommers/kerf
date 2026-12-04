"""G-code emitter: E-01..E-05, E-08 (plan section 6, amendments A7, A26)."""

from __future__ import annotations

import math
import re
from collections.abc import Iterator

import numpy as np
import pytest
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st

from kerf.core.geometry import Pt
from kerf.core.machine import MachineProfile
from kerf.gcode.emit import EmitOptions, emit_gcode
from kerf.gcode.parse import parse_gcode
from kerf.plan.ir import Move, RasterRow, RasterRows, Toolpath
from kerf.plan.job import JobPlan


def plan_of(*tps: Toolpath) -> JobPlan:
    return JobPlan(tuple(tps), None, None, 0.0, ())


def line_tp(moves: list[Move], laser_on: str = "M4", air: bool = False) -> Toolpath:
    return Toolpath("L", "line", laser_on, air, moves)  # type: ignore[arg-type]


def emit(plan: JobPlan, **kw: object) -> list[str]:
    opt = EmitOptions(**{"s_max": 1000, "air": "manual", "header_comment": False, **kw})  # type: ignore[arg-type]
    return list(emit_gcode(plan, opt))


@pytest.mark.case("E-01")
def test_header_footer_contract() -> None:
    plan = plan_of(line_tp([Move(0, 0, 0, None), Move(10, 0, 0.5, 1000)]))
    assert emit(plan) == [
        "G21",
        "G90",
        "M5 S0",
        "M4 S0",
        "G0 X0.000 Y0.000",
        "G1 X10.000 F1000 S500",
        "M5 S0",
    ]


@pytest.mark.case("E-01")
def test_header_comment_comes_first_and_is_a_comment() -> None:
    plan = plan_of(line_tp([Move(0, 0, 0, None), Move(1, 0, 1.0, 600)]))
    lines = emit(plan, header_comment=True)
    assert lines[0].startswith(";")
    code = [ln for ln in lines if not ln.startswith(";")]
    assert code[:3] == ["G21", "G90", "M5 S0"]


@pytest.mark.case("E-01")
def test_return_to_and_m3_and_never_bare() -> None:
    plan = plan_of(line_tp([Move(0, 0, 0, None), Move(5, 5, 1.0, 900)], laser_on="M3"))
    lines = emit(plan, return_to=Pt(1.0, 2.0))
    assert "M3 S0" in lines
    assert lines[-2:] == ["M5 S0", "G0 X1.000 Y2.000"]
    assert not any(re.fullmatch(r"M[34]", ln) for ln in lines)


@pytest.mark.case("E-02")
def test_modal_suppression_and_g0_iff_no_feed() -> None:
    plan = plan_of(
        line_tp(
            [
                Move(0, 0, 0, None),
                Move(10, 0, 0.5, 1000),
                Move(10, 10, 0.5, 1000),  # same F and S: neither repeated
                Move(0, 10, 0.25, 1000),  # S changes only
                Move(0, 0, 0.0, 1000),  # power 0 with a feed: G1 S0 (A7)
                Move(5, 5, 0.0, None),  # rapid
            ]
        )
    )
    lines = emit(plan)
    body = lines[lines.index("M4 S0") + 1 : -1]
    assert body == [
        "G0 X0.000 Y0.000",
        "G1 X10.000 F1000 S500",
        "G1 Y10.000",
        "G1 X0.000 S250",
        "G1 Y0.000 S0",
        "G0 X5.000 Y5.000",
    ]


@pytest.mark.case("E-02")
def test_modal_state_forgotten_after_m5() -> None:
    a = line_tp([Move(0, 0, 0, None), Move(10, 0, 0.5, 1000)])
    b = line_tp([Move(20, 0, 0, None), Move(30, 0, 0.5, 1000)])
    lines = emit(plan_of(a, b))
    assert lines.count("G1 X10.000 F1000 S500") == 1
    assert "G1 X30.000 F1000 S500" in lines  # F and S re-sent after M5 S0 (A7)


@pytest.mark.case("E-03")
@pytest.mark.parametrize(
    ("power", "s_max", "expect"),
    [(0.0004, 1000, "S0"), (1.0, 1000, "S1000"), (0.5, 255, "S128"), (1.0, 255, "S255")],
)
def test_power_to_s(power: float, s_max: int, expect: str) -> None:
    plan = plan_of(line_tp([Move(0, 0, 0, None), Move(1, 0, power, 500), Move(2, 0, power, 500)]))
    lines = emit(plan, s_max=s_max)
    g1 = [ln for ln in lines if ln.startswith("G1")]
    if expect == "S0":
        assert all("S" not in ln or ln.endswith("S0") for ln in g1)  # sub-resolution = S0
        assert not any(re.search(r"S[1-9]", ln) for ln in g1)
    else:
        assert g1[0].endswith(expect)


@pytest.mark.case("E-03")
def test_sub_resolution_power_without_feed_is_a_rapid() -> None:
    plan = plan_of(line_tp([Move(0, 0, 0.0004, None)]))
    assert "G0 X0.000 Y0.000" in emit(plan)


@pytest.mark.case("E-04")
def test_negative_zero_normalised_and_nonfinite_rejected() -> None:
    plan = plan_of(line_tp([Move(-0.0001, -0.0, 0, None), Move(-0.0002, 1, 1.0, 100)]))
    out = "\n".join(emit(plan))
    assert "-0.000" not in out
    with pytest.raises(ValueError, match="finite"):
        emit(plan_of(line_tp([Move(math.nan, 0, 0, None)])))
    with pytest.raises(ValueError, match="finite"):
        emit(plan_of(line_tp([Move(0, math.inf, 0, None)])))


def _coord() -> st.SearchStrategy[float]:
    return st.floats(min_value=-2000, max_value=2000, allow_nan=False, allow_infinity=False)


_move = st.builds(
    lambda x, y, p, f: Move(x, y, p if f is not None else 0.0, f),
    _coord(),
    _coord(),
    st.floats(min_value=0, max_value=1),
    st.one_of(st.none(), st.floats(min_value=1, max_value=60000)),
)
_tp = st.builds(
    lambda ms, m3, air: Toolpath("L", "line", "M3" if m3 else "M4", air, ms),
    st.lists(_move, min_size=1, max_size=15),
    st.booleans(),
    st.booleans(),
)
_BAD = re.compile(r"G20|G28|\$|Z|-0\.0+(?!\d)|nan|inf", re.IGNORECASE)


@pytest.mark.case("E-04")
@settings(max_examples=80, deadline=None, suppress_health_check=[HealthCheck.too_slow])
@given(
    tps=st.lists(_tp, min_size=1, max_size=4),
    air=st.sampled_from(["manual", "M7", "M8"]),
    s_max=st.sampled_from([255, 1000, 12000]),
    decimals=st.integers(min_value=1, max_value=4),
)
def test_output_invariants(tps: list[Toolpath], air: str, s_max: int, decimals: int) -> None:
    lines = emit(plan_of(*tps), air=air, s_max=s_max, decimals=decimals, header_comment=True)
    for ln in lines:
        assert len(ln) <= 70
        if ln.startswith(";"):
            continue
        assert not _BAD.search(ln), ln
        assert ln == ln.strip()
        if ln.startswith(("M3", "M4")):
            assert " S" in ln
    code = [ln for ln in lines if not ln.startswith(";")]
    assert code[:3] == ["G21", "G90", "M5 S0"]
    assert code[-1 if air == "manual" else -2] == "M5 S0"
    assert not any(ln.startswith(("G20", "G28", "G30")) for ln in code)


def _grid(n: int) -> st.SearchStrategy[float]:
    return st.integers(min_value=-n, max_value=n).map(lambda i: i / 1000)


_rt_move = st.builds(
    lambda x, y, k, f: Move(x, y, k / 1000 if f is not None else 0.0, f),
    _grid(300_000),
    _grid(300_000),
    st.integers(min_value=0, max_value=1000),
    st.one_of(st.none(), st.integers(min_value=1, max_value=60000).map(float)),
)


@pytest.mark.case("E-05")
@settings(max_examples=80, deadline=None, suppress_health_check=[HealthCheck.too_slow])
@given(
    moves=st.lists(_rt_move, min_size=1, max_size=30),
    split=st.integers(min_value=0, max_value=30),
)
def test_round_trip(moves: list[Move], split: int) -> None:
    flat: list[Move] = []
    for m in moves:  # consecutive identical points are dropped by the emitter
        if not flat or (m.x, m.y) != (flat[-1].x, flat[-1].y):
            flat.append(m)
    cut = min(split, len(flat))
    tps = [line_tp(flat[:cut]), line_tp(flat[cut:])] if 0 < cut < len(flat) else [line_tp(flat)]
    back = list(parse_gcode(emit(plan_of(*tps))))
    assert len(back) == len(flat)
    for a, b in zip(flat, back, strict=True):
        assert (b.x, b.y) == pytest.approx((a.x, a.y), abs=1e-3)
        assert b.power == pytest.approx(a.power, abs=1e-9)
        assert b.feed == a.feed


@pytest.mark.case("E-08")
def test_air_m8_brackets_air_layers() -> None:
    on = line_tp([Move(0, 0, 0, None), Move(5, 0, 1.0, 500)], air=True)
    off = line_tp([Move(0, 5, 0, None), Move(5, 5, 1.0, 500)], air=False)
    lines = emit(plan_of(on, off), air="M8")
    assert lines.index("M8") < lines.index("M4 S0")
    first_close = lines.index("M9")
    assert first_close < lines.index("G0 X0.000 Y5.000")  # air off before the dry layer
    assert lines.count("M8") == 1
    assert lines[-2:] == ["M5 S0", "M9"]


@pytest.mark.case("E-08")
def test_air_m7_and_manual() -> None:
    tp = line_tp([Move(0, 0, 0, None), Move(5, 0, 1.0, 500)], air=True)
    assert "M7" in emit(plan_of(tp), air="M7")
    manual = emit(plan_of(tp), air="manual")
    assert not any(ln in ("M7", "M8", "M9") for ln in manual)


def test_options_default_air_from_machine() -> None:
    m = MachineProfile(
        id="m", name="m", vendor="v", model="x", bed_w_mm=100, bed_h_mm=100, air="M8", s_max=255
    )
    opt = EmitOptions.from_machine(m)
    assert (opt.air, opt.s_max, opt.decimals) == ("M8", 255, 3)
    assert EmitOptions.from_machine(m, air="manual").air == "manual"


def _raster(counter: list[int]) -> RasterRows:
    def rows() -> Iterator[RasterRow]:
        counter[0] += 1
        for i, rev in enumerate((False, True)):
            yield RasterRow(
                float(i),
                np.array([1.0, 3.0]),
                np.array([2.0, 4.0]),
                np.array([0.5, 1.0]),
                rev,
            )

    return RasterRows(rows, 3000.0, 1.0)


def test_raster_emitted_lazily_from_moves() -> None:
    counter = [0]
    tp = Toolpath("I", "image", "M4", False, _raster(counter))
    it = emit_gcode(plan_of(tp), EmitOptions(s_max=1000, air="manual", header_comment=False))
    assert iter(it) is it
    assert counter[0] == 0  # nothing planned until iterated
    lines = list(it)
    assert counter[0] == 1
    assert "G1 X1.000 F3000" in lines  # overscan lead-in keeps constant speed
    assert "G1 X2.000 S500" in lines
    assert lines[-1] == "M5 S0"
    back = list(parse_gcode(lines))
    assert back[0].feed is None
    assert back[0].x == pytest.approx(0.0)


@pytest.mark.case("E-06")
def test_deterministic() -> None:
    plan = plan_of(line_tp([Move(0, 0, 0, None), Move(1.23456, 2.5, 0.3333, 777.7)]))
    assert emit(plan) == emit(plan)
    assert "G1 X1.235 Y2.500 F777.7 S333" in emit(plan)


def test_decimals_option() -> None:
    plan = plan_of(line_tp([Move(0, 0, 0, None), Move(1.23456, 2.5, 1.0, 100)]))
    assert "G1 X1.23 Y2.50 F100 S1000" in emit(plan, decimals=2)
