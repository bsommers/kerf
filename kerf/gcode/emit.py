"""JobPlan -> GRBL G-code (plan 4.3, A7, A26). Pure, lazy and byte-deterministic."""

from __future__ import annotations

import math
from collections.abc import Iterator
from dataclasses import dataclass
from typing import Literal

from kerf.core.geometry import Pt
from kerf.core.machine import MachineProfile
from kerf.plan.ir import Move, RasterRows, Toolpath
from kerf.plan.job import JobPlan

AirMode = Literal["manual", "M7", "M8"]


@dataclass(frozen=True)
class EmitOptions:
    s_max: int
    air: AirMode = "manual"
    decimals: int = 3
    header_comment: bool = True
    return_to: Pt | None = None  # append "G0 X.. Y.." after the job; None = stay (no auto-return)

    def __post_init__(self) -> None:
        if self.s_max <= 0:
            raise ValueError("s_max must be positive")
        if not 0 <= self.decimals <= 6:
            raise ValueError("decimals must be 0..6")

    @classmethod
    def from_machine(
        cls,
        machine: MachineProfile,
        *,
        air: AirMode | None = None,
        decimals: int = 3,
        header_comment: bool = True,
        return_to: Pt | None = None,
    ) -> EmitOptions:
        """Options whose ``s_max`` and ``air`` default from the machine profile."""
        return cls(
            machine.s_max,
            machine.air if air is None else air,
            decimals,
            header_comment,
            return_to,
        )


def _num(v: float, decimals: int) -> str:
    """Quantise half-even to ``decimals`` and format; ``-0.000`` becomes ``0.000``."""
    if not math.isfinite(v):
        raise ValueError(f"coordinate must be finite, got {v!r}")
    s = f"{round(v, decimals):.{decimals}f}"
    if s[0] == "-" and not s.strip("-0."):
        return s[1:]
    return s


def _feed(v: float) -> str:
    """Feed in mm/min with at most one decimal (``1000`` not ``1000.0``)."""
    if not math.isfinite(v) or v <= 0:
        raise ValueError(f"feed must be finite and positive, got {v!r}")
    s = f"{max(round(v, 1), 0.1):.1f}"
    return s[:-2] if s.endswith(".0") else s


def _iter_moves(tp: Toolpath) -> Iterator[Move]:
    if isinstance(tp.moves, RasterRows):
        return tp.moves.moves()
    return iter(tp.moves)


def emit_gcode(plan: JobPlan, opt: EmitOptions) -> Iterator[str]:
    """Yield G-code lines (no newlines). Deterministic: same (plan, opt) -> same lines."""
    dec = opt.decimals
    s_max = opt.s_max
    air_on = {"M7": "M7", "M8": "M8"}.get(opt.air)
    if opt.header_comment:
        yield "; Kerf G-code"
        yield f"; toolpaths: {len(plan.toolpaths)}"
    yield "G21"
    yield "G90"
    yield "M5 S0"
    f_cur: str | None = None
    s_cur: int | None = None
    x_cur: str | None = None
    y_cur: str | None = None
    air_open = False
    for n, tp in enumerate(plan.toolpaths):
        want_air = tp.air and air_on is not None
        if n:
            yield "M5 S0"  # close the previous toolpath
            f_cur = s_cur = None  # A7: S and F are forgotten after M5 S0
        if air_open and not want_air:
            yield "M9"
            air_open = False
        if want_air and not air_open and air_on is not None:
            yield air_on
            air_open = True
        yield f"{tp.laser_on} S0"
        s_cur = 0
        for m in _iter_moves(tp):
            x = _num(m.x, dec)
            y = _num(m.y, dec)
            if x == x_cur and y == y_cur:
                continue
            if m.feed is None:
                word = "G0"
                tail = ""
            else:
                word = "G1"
                tail = ""
                f = _feed(m.feed)
                if f != f_cur:
                    f_cur = f
                    tail = f" F{f}"
                s = min(max(round(m.power * s_max), 0), s_max)
                if s != s_cur:
                    s_cur = s
                    tail += f" S{s}"
            if x != x_cur and y != y_cur:
                yield f"{word} X{x} Y{y}{tail}"
            elif x != x_cur:
                yield f"{word} X{x}{tail}"
            else:
                yield f"{word} Y{y}{tail}"
            x_cur, y_cur = x, y
    yield "M5 S0"
    if opt.air != "manual":
        yield "M9"
    if opt.return_to is not None:
        yield f"G0 X{_num(opt.return_to.x, dec)} Y{_num(opt.return_to.y, dec)}"
