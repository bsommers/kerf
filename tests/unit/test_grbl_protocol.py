"""GRBL protocol parser tests (Q-01, Q-02, Q-03, tables)."""

from __future__ import annotations

import pytest

from kerf.core.geometry import Pt
from kerf.grbl.protocol import (
    ALARM_TEXT,
    ERROR_TEXT,
    RT,
    Alarm,
    Bracket,
    Error,
    Feedback,
    MachineState,
    Ok,
    Setting,
    Status,
    StatusReport,
    Unknown,
    Welcome,
    describe_alarm,
    describe_error,
    parse_line,
    parse_settings,
)


def _st(line: str) -> StatusReport:
    m = parse_line(line)
    assert isinstance(m, Status), m
    return m.report


@pytest.mark.case("Q-01")
def test_simple_messages() -> None:
    assert parse_line("ok") == Ok()
    assert parse_line("ok\r\n") == Ok()
    assert parse_line("error:20") == Error(20)
    assert parse_line("ALARM:1\r") == Alarm(1)


@pytest.mark.case("Q-01")
@pytest.mark.parametrize(
    ("line", "ver"),
    [
        ("Grbl 1.1f ['$' for help]", "1.1f"),
        ("Grbl 1.1h ['$' for help]", "1.1h"),
        ("GrblHAL 1.1f ['$' or '$HELP' for help]", "1.1f"),
    ],
)
def test_welcome(line: str, ver: str) -> None:
    assert parse_line(line) == Welcome(ver)


@pytest.mark.case("Q-01")
def test_settings_and_brackets() -> None:
    assert parse_line("$110=10000.000") == Setting(110, "10000.000")
    assert parse_line("[MSG:Reset to continue]") == Feedback("Reset to continue")
    gc = "G0 G54 G17 G21 G90 G94 M5 M9 T0 F0 S0"
    assert parse_line(f"[GC:{gc}]") == Bracket("GC", gc)
    assert parse_line("[OPT:V,15,128]") == Bracket("OPT", "V,15,128")
    assert parse_line("[VER:1.1f.20170801:]") == Bracket("VER", "1.1f.20170801:")
    assert parse_line("[G54:0.000,0.000,0.000]") == Bracket("G54", "0.000,0.000,0.000")
    assert parse_settings(["$110=1", "ok", "$120=2.5", "junk"]) == {110: "1", 120: "2.5"}


@pytest.mark.case("Q-02")
def test_status_mpos_only() -> None:
    r = _st("<Idle|MPos:1.000,2.000,0.000|FS:0,0>")
    assert r.state is MachineState.IDLE
    assert r.mpos == Pt(1.0, 2.0)
    assert r.wpos is None
    assert r.wco is None
    assert (r.feed, r.spindle) == (0.0, 0.0)
    assert r.pins == ""
    assert r.accessories == ""
    assert r.substate is None


@pytest.mark.case("Q-02")
def test_status_wpos_only() -> None:
    r = _st("<Run|WPos:3.5,-4.25,0.000>")
    assert r.state is MachineState.RUN
    assert r.wpos == Pt(3.5, -4.25)
    assert r.mpos is None


@pytest.mark.case("Q-02")
def test_status_wco_derivation() -> None:
    r = _st("<Idle|MPos:10,20,0|WCO:1,2,0>")
    assert r.wpos == Pt(9, 18)
    assert r.wco == Pt(1, 2)
    r = _st("<Idle|WPos:9,18,0|WCO:1,2,0>")
    assert r.mpos == Pt(10, 20)


@pytest.mark.case("Q-02")
def test_status_substates() -> None:
    assert _st("<Hold:0|MPos:0,0,0>").substate == 0
    r = _st("<Door:1|MPos:0,0,0>")
    assert r.state is MachineState.DOOR
    assert r.substate == 1


@pytest.mark.case("Q-02")
def test_status_misc_fields() -> None:
    r = _st("<Run|MPos:0,0,0|Bf:15,128|FS:500,1000|Ov:100,100,100|Pn:XYZ|A:SFM|Ln:99>")
    assert (r.planner_free, r.rx_free) == (15, 128)
    assert (r.feed, r.spindle) == (500.0, 1000.0)
    assert r.ov == (100, 100, 100)
    assert r.pins == "XYZ"
    assert r.accessories == "SFM"
    assert r.line_number == 99
    assert _st("<Run|MPos:0,0,0|F:500>").feed == 500.0


@pytest.mark.case("Q-02")
def test_status_axes_count_and_unknown_field() -> None:
    assert _st("<Idle|MPos:1,2>").mpos == Pt(1, 2)
    assert _st("<Idle|MPos:1,2,3,4>").mpos == Pt(1, 2)
    assert _st("<Idle|MPos:1,2,3,4,5,6>").mpos == Pt(1, 2)
    r = _st("<Idle|MPos:1,2,3|Xyz:whatever|FS:1,2>")
    assert r.mpos == Pt(1, 2)
    assert r.feed == 1.0


@pytest.mark.case("Q-03")
@pytest.mark.parametrize(
    "line",
    [
        "",
        "   ",
        "\r\n",
        "<Idle|MPos:1,2",
        "<Idle|MPos:a,b,c>",
        "<Idle|MPos:nan,1,2>",
        "<Idle|MPos:1>",
        "<Bogus|MPos:1,2,3>",
        "<Idle|Bf:1>",
        "<Idle|Ov:1,2>",
        "error:",
        "error:abc",
        "ALARM:x",
        "$abc=1",
        "[MSG:unterminated",
        "\x00\xff\x18\x84garbage",
        "hello world",
    ],
)
def test_garbage_is_unknown(line: str) -> None:
    assert isinstance(parse_line(line), Unknown)


@pytest.mark.case("Q-03")
def test_empty_raw() -> None:
    assert parse_line("") == Unknown("")


@pytest.mark.case("Q-03")
def test_long_lines() -> None:
    assert isinstance(parse_line("ok" + " " * 10_000), Unknown)
    assert isinstance(parse_line("<Idle|" + "MPos:1,2|" * 2000 + ">"), Unknown)


def test_tables() -> None:
    assert all(1 <= k <= 38 for k in ERROR_TEXT)
    assert all(1 <= k <= 9 for k in ALARM_TEXT)
    assert set(ALARM_TEXT) == set(range(1, 10))
    assert describe_error(20) == ERROR_TEXT[20]
    assert describe_error(999) == "Unknown error 999"
    assert describe_alarm(1) == ALARM_TEXT[1]
    assert describe_alarm(99) == "Unknown alarm 99"


def test_rt_bytes() -> None:
    vals = [m.value for m in RT]
    assert len(set(vals)) == len(vals)
    assert RT.SPINDLE_STOP.value == b"\x9e"
    assert RT.SAFETY_DOOR.value == b"\x84"
