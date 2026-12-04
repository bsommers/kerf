"""GRBL 1.1 line parser, message types, error/alarm tables and realtime bytes.

``parse_line`` is total: it never raises for any ``str`` input.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from enum import Enum, StrEnum
from types import MappingProxyType

from kerf.core.geometry import Pt

MAX_LINE = 4096


class MachineState(StrEnum):
    IDLE = "Idle"
    RUN = "Run"
    HOLD = "Hold"
    JOG = "Jog"
    ALARM = "Alarm"
    DOOR = "Door"
    CHECK = "Check"
    HOME = "Home"
    SLEEP = "Sleep"
    UNKNOWN = "Unknown"


@dataclass(frozen=True, slots=True)
class StatusReport:
    state: MachineState
    substate: int | None = None
    mpos: Pt | None = None
    wpos: Pt | None = None
    wco: Pt | None = None
    feed: float | None = None
    spindle: float | None = None
    planner_free: int | None = None
    rx_free: int | None = None
    line_number: int | None = None
    ov: tuple[int, int, int] | None = None
    pins: str = ""
    accessories: str = ""


@dataclass(frozen=True, slots=True)
class Ok:
    pass


@dataclass(frozen=True, slots=True)
class Error:
    code: int


@dataclass(frozen=True, slots=True)
class Alarm:
    code: int


@dataclass(frozen=True, slots=True)
class Status:
    report: StatusReport


@dataclass(frozen=True, slots=True)
class Welcome:
    version: str


@dataclass(frozen=True, slots=True)
class Setting:
    n: int
    value: str


@dataclass(frozen=True, slots=True)
class Feedback:
    text: str


@dataclass(frozen=True, slots=True)
class Bracket:
    kind: str
    body: str


@dataclass(frozen=True, slots=True)
class Unknown:
    raw: str


GrblMsg = Ok | Error | Alarm | Status | Welcome | Setting | Feedback | Bracket | Unknown

_INT = re.compile(r"[0-9]{1,9}")
_NUM = re.compile(r"[+-]?(?:[0-9]+\.?[0-9]*|\.[0-9]+)")
_WELCOME = re.compile(r"Grbl(?:HAL)?\s+(\S+)", re.IGNORECASE)
_SETTING = re.compile(r"\$([0-9]{1,5})=(.*)", re.DOTALL)
_BRACKET = re.compile(r"\[([A-Za-z0-9_.]{1,16}):(.*)\]", re.DOTALL)
_STATES = {s.value: s for s in MachineState if s is not MachineState.UNKNOWN}


class _BadFieldError(Exception):
    """Internal: malformed status field."""


def _int(s: str) -> int:
    if not _INT.fullmatch(s):
        raise _BadFieldError
    return int(s)


def _num(s: str) -> float:
    if not _NUM.fullmatch(s) or len(s) > 32:
        raise _BadFieldError
    return float(s)


def _pt(s: str) -> Pt:
    parts = s.split(",")
    if not 2 <= len(parts) <= 6:
        raise _BadFieldError
    vals = [_num(p) for p in parts]
    return Pt(vals[0], vals[1])


def _parse_status(body: str) -> StatusReport:
    fields = body.split("|")
    head, _, sub = fields[0].partition(":")
    state = _STATES.get(head)
    if state is None:
        raise _BadFieldError
    substate = _int(sub) if sub else None
    mpos = wpos = wco = None
    feed = spindle = None
    planner = rx = ln = None
    ov: tuple[int, int, int] | None = None
    pins = acc = ""
    for f in fields[1:]:
        key, sep, val = f.partition(":")
        if not sep:
            raise _BadFieldError
        if key == "MPos":
            mpos = _pt(val)
        elif key == "WPos":
            wpos = _pt(val)
        elif key == "WCO":
            wco = _pt(val)
        elif key == "Bf":
            a, c, b = val.partition(",")
            if not c:
                raise _BadFieldError
            planner, rx = _int(a), _int(b)
        elif key == "FS":
            a, c, b = val.partition(",")
            if not c:
                raise _BadFieldError
            feed, spindle = _num(a), _num(b)
        elif key == "F":
            feed = _num(val)
        elif key == "Ln":
            ln = _int(val)
        elif key == "Ov":
            p = val.split(",")
            if len(p) != 3:
                raise _BadFieldError
            ov = (_int(p[0]), _int(p[1]), _int(p[2]))
        elif key == "Pn":
            pins = val
        elif key == "A":
            acc = val
        # unknown fields are ignored
    if wco is not None:
        if mpos is not None and wpos is None:
            wpos = Pt(mpos.x - wco.x, mpos.y - wco.y)
        elif wpos is not None and mpos is None:
            mpos = Pt(wpos.x + wco.x, wpos.y + wco.y)
    return StatusReport(
        state, substate, mpos, wpos, wco, feed, spindle, planner, rx, ln, ov, pins, acc
    )


def _parse(s: str) -> GrblMsg:
    if s == "ok":
        return Ok()
    if s.startswith("error:"):
        return Error(_int(s[6:]))
    if s.startswith("ALARM:"):
        return Alarm(_int(s[6:]))
    if s.startswith("<"):
        if not s.endswith(">"):
            raise _BadFieldError
        return Status(_parse_status(s[1:-1]))
    if s.startswith("$"):
        m = _SETTING.fullmatch(s)
        if m is None:
            raise _BadFieldError
        return Setting(int(m.group(1)), m.group(2).strip())
    if s.startswith("["):
        m = _BRACKET.fullmatch(s)
        if m is None:
            raise _BadFieldError
        if m.group(1) == "MSG":
            return Feedback(m.group(2).strip())
        return Bracket(m.group(1), m.group(2))
    m = _WELCOME.match(s)
    if m is not None:
        return Welcome(m.group(1))
    raise _BadFieldError


def parse_line(line: str) -> GrblMsg:
    """Parse one GRBL output line. Never raises."""
    try:
        if len(line) > MAX_LINE + 16:
            return Unknown(line[:64])
        s = line.strip()
        if len(s) > MAX_LINE:
            return Unknown(s[:64])
        if not s:
            return Unknown("")
        try:
            return _parse(s)
        except (_BadFieldError, ValueError):
            return Unknown(s)
    except Exception:
        return Unknown("")


def parse_settings(lines: Iterable[str]) -> dict[int, str]:
    out: dict[int, str] = {}
    for ln in lines:
        msg = parse_line(ln)
        if isinstance(msg, Setting):
            out[msg.n] = msg.value
    return out


class RT(bytes, Enum):
    STATUS = b"?"
    HOLD = b"!"
    RESUME = b"~"
    RESET = b"\x18"
    SAFETY_DOOR = b"\x84"
    JOG_CANCEL = b"\x85"
    FEED_100 = b"\x90"
    FEED_P10 = b"\x91"
    FEED_M10 = b"\x92"
    FEED_P1 = b"\x93"
    FEED_M1 = b"\x94"
    RAPID_100 = b"\x95"
    RAPID_50 = b"\x96"
    RAPID_25 = b"\x97"
    SPINDLE_100 = b"\x99"
    SPINDLE_P10 = b"\x9a"
    SPINDLE_M10 = b"\x9b"
    SPINDLE_P1 = b"\x9c"
    SPINDLE_M1 = b"\x9d"
    SPINDLE_STOP = b"\x9e"


ERROR_TEXT: Mapping[int, str] = MappingProxyType(
    {
        1: "G-code words consist of a letter and a value. Letter was not found.",
        2: "Numeric value format is not valid or missing an expected value.",
        3: "Grbl '$' system command was not recognized or supported.",
        4: "Negative value received for an expected positive value.",
        5: "Homing cycle is not enabled via settings.",
        6: "Minimum step pulse time must be greater than 3usec.",
        7: "EEPROM read failed. Reset and restored to default values.",
        8: "Grbl '$' command cannot be used unless Grbl is IDLE.",
        9: "G-code locked out during alarm or jog state.",
        10: "Soft limits cannot be enabled without homing also enabled.",
        11: "Max characters per line exceeded. Line was not processed and executed.",
        12: "Grbl '$' setting value exceeds the maximum step rate supported.",
        13: "Safety door detected as opened and door state initiated.",
        14: "Build info or startup line exceeded EEPROM line length limit.",
        15: "Jog target exceeds machine travel. Command ignored.",
        16: "Jog command with no '=' or contains prohibited g-code.",
        17: "Laser mode requires PWM output.",
        20: "Unsupported or invalid g-code command found in block.",
        21: "More than one g-code command from same modal group found in block.",
        22: "Feed rate has not yet been set or is undefined.",
        23: "G-code command in block requires an integer value.",
        24: "More than one g-code command that requires axis words found in block.",
        25: "Repeated g-code word found in block.",
        26: "No axis words found in block for command or modal state that requires them.",
        27: "Line number value is invalid.",
        28: "G-code command is missing a required value word.",
        29: "G59.x work coordinate systems are not supported.",
        30: "G53 only allowed with G0 and G1 motion modes.",
        31: "Axis words found in block when no command or current modal state uses them.",
        32: "G2 and G3 arcs require at least one in-plane axis word.",
        33: "Motion command target is invalid.",
        34: "Arc radius value is invalid.",
        35: "G2 and G3 arcs require at least one in-plane offset word.",
        36: "Unused value words found in block.",
        37: "G43.1 dynamic tool length offset is not assigned to configured tool length axis.",
        38: "Tool number greater than max supported value.",
    }
)

ALARM_TEXT: Mapping[int, str] = MappingProxyType(
    {
        1: "Hard limit triggered. Position likely lost. Re-homing is highly recommended.",
        2: "G-code motion target exceeds machine travel. Position retained; alarm may be unlocked.",
        3: "Reset while in motion. Position not guaranteed. Re-homing is highly recommended.",
        4: "Probe fail. Probe not in expected initial state before probe cycle.",
        5: "Probe fail. Probe did not contact the workpiece within programmed travel.",
        6: "Homing fail. Reset during active homing cycle.",
        7: "Homing fail. Safety door was opened during active homing cycle.",
        8: "Homing fail. Cycle failed to clear limit switch when pulling off.",
        9: "Homing fail. Could not find limit switch within search distance.",
    }
)


def describe_error(code: int) -> str:
    return ERROR_TEXT.get(code, f"Unknown error {code}")


def describe_alarm(code: int) -> str:
    return ALARM_TEXT.get(code, f"Unknown alarm {code}")
