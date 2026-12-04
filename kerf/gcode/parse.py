"""Parse the emitted G-code subset back into Moves (preview = output, D4)."""

from __future__ import annotations

import re
from collections.abc import Iterable, Iterator

from kerf.core.errors import GcodeParseError
from kerf.plan.ir import Move

_PAREN = re.compile(r"\([^)]*\)")
_WORD = re.compile(r"([A-Z])\s*([-+]?(?:\d+\.?\d*|\.\d+))")
_G_OK = {0, 1, 21, 90, 91}
_M_OK = {3, 4, 5, 7, 8, 9}


def _clean(raw: str) -> str:
    s = _PAREN.sub(" ", raw.split(";", 1)[0])
    return s.upper().strip()


def _words(line_no: int, text: str) -> list[tuple[str, float]]:
    out: list[tuple[str, float]] = []
    pos = 0
    while pos < len(text):
        if text[pos] in " \t":
            pos += 1
            continue
        m = _WORD.match(text, pos)
        if m is None:
            raise GcodeParseError(line_no, f"cannot parse {text[pos:]!r}")
        out.append((m.group(1), float(m.group(2))))
        pos = m.end()
    return out


def parse_gcode(lines: Iterable[str], y_scale: float = 1.0, s_max: int = 1000) -> Iterator[Move]:
    """Yield one Move per motion line (G0 -> feed None, power 0).

    Supported: G0 G1 G21 G90 G91 M3 M4 M5 (M7 M8 M9 are accepted and ignored), S F X Y,
    ``;`` and ``(...)`` comments. Power is S / ``s_max`` while M3/M4 is active. Y is divided
    by ``y_scale`` (A11) so a rotary program previews in surface coordinates.
    Raises GcodeParseError(line_no) for anything else, including arcs, G20 and Z words.
    """
    if y_scale == 0:
        raise ValueError("y_scale must be non-zero")
    x = y = 0.0
    feed: float | None = None
    s = 0.0
    laser = False
    relative = False
    motion: int | None = None
    for line_no, raw in enumerate(lines, 1):
        text = _clean(raw)
        if not text:
            continue
        has_x = has_y = False
        nx, ny = x, y
        for letter, val in _words(line_no, text):
            if letter == "G":
                g = int(val)
                if g != val or g not in _G_OK:
                    raise GcodeParseError(line_no, f"unsupported G{val:g}")
                if g in (0, 1):
                    motion = g
                elif g == 90:
                    relative = False
                elif g == 91:
                    relative = True
            elif letter == "M":
                mc = int(val)
                if mc != val or mc not in _M_OK:
                    raise GcodeParseError(line_no, f"unsupported M{val:g}")
                if mc in (3, 4):
                    laser = True
                elif mc == 5:
                    laser = False
            elif letter == "S":
                if val < 0:
                    raise GcodeParseError(line_no, "negative S")
                s = val
            elif letter == "F":
                if val <= 0:
                    raise GcodeParseError(line_no, "F must be positive")
                feed = val
            elif letter == "X":
                nx = x + val if relative else val
                has_x = True
            elif letter == "Y":
                ny = y + val if relative else val
                has_y = True
            else:
                raise GcodeParseError(line_no, f"unsupported word {letter}")
        if not (has_x or has_y):
            continue
        if motion is None:
            raise GcodeParseError(line_no, "motion without G0 or G1")
        x, y = nx, ny
        if motion == 0:
            yield Move(x, y / y_scale, 0.0, None)
        else:
            if feed is None:
                raise GcodeParseError(line_no, "G1 before any F")
            yield Move(x, y / y_scale, s / s_max if laser else 0.0, feed)
