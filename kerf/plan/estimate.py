"""Job time estimate: trapezoidal when the profile knows its acceleration, else constant feed.

Rasters are walked row by row (never expanded to Moves). Settings are read from the
profile's probed ``$`` table: ``$110/$111`` max rate (mm/min), ``$120/$121`` accel (mm/s^2).
"""

from __future__ import annotations

import math
from collections.abc import Iterable, Sequence

from kerf.core.geometry import Pt, apply
from kerf.core.machine import MachineProfile
from kerf.plan.ir import Move, RasterRows, Toolpath

# Rapid rate (mm/min) used for an axis when the profile has no ``$110/$111``.
DEFAULT_RAPID_MM_MIN = 3000.0
_EPS = 1e-9


def machine_limits(
    machine: MachineProfile | None,
) -> tuple[tuple[float, float], tuple[float, float] | None]:
    """Return ((max_x, max_y) in mm/min, (accel_x, accel_y) in mm/s^2 or None)."""
    probed = machine.probed if machine is not None and machine.probed else {}

    def num(key: int) -> float | None:
        raw = probed.get(key)
        if raw is None:
            return None
        try:
            v = float(raw)
        except ValueError:
            return None
        return v if v > 0 else None

    rate = (num(110) or DEFAULT_RAPID_MM_MIN, num(111) or DEFAULT_RAPID_MM_MIN)
    ax, ay = num(120), num(121)
    accel = (ax, ay) if ax is not None and ay is not None else None
    return rate, accel


def _dir_limit(dx: float, dy: float, lim: tuple[float, float]) -> float:
    """Largest value of a per-axis limit that a move along (dx, dy) can sustain."""
    n = math.hypot(dx, dy)
    out = math.inf
    for d, lm in ((dx, lim[0]), (dy, lim[1])):
        if abs(d) > _EPS:
            out = min(out, lm * n / abs(d))
    return out


def _seg_time(length: float, u: float, w: float, v: float, a: float) -> float:
    d_acc = (v * v - u * u) / (2 * a)
    d_dec = (v * v - w * w) / (2 * a)
    if d_acc + d_dec <= length:
        return (v - u) / a + (v - w) / a + (length - d_acc - d_dec) / v
    vp = math.sqrt(max((2 * a * length + u * u + w * w) / 2, 0.0))
    return (vp - u) / a + (vp - w) / a


class _Clock:
    """Accumulates time over segments (lengths mm, speeds mm/s)."""

    def __init__(self, accel: tuple[float, float] | None) -> None:
        self.accel = accel
        self.seconds = 0.0

    def single(self, dx: float, dy: float, v: float) -> None:
        """A segment that starts and ends at rest."""
        length = math.hypot(dx, dy)
        if length < _EPS or v <= 0:
            return
        if self.accel is None:
            self.seconds += length / v
            return
        a = _dir_limit(dx, dy, self.accel)
        self.seconds += _seg_time(length, 0.0, 0.0, v, a)

    def chain(self, segs: list[tuple[float, float, float]]) -> None:
        """Consecutive feed segments ``(dx, dy, v)`` with junction-speed planning."""
        segs = [s for s in segs if math.hypot(s[0], s[1]) >= _EPS and s[2] > 0]
        if not segs:
            return
        if self.accel is None:
            self.seconds += sum(math.hypot(dx, dy) / v for dx, dy, v in segs)
            return
        acc = self.accel
        n = len(segs)
        lens = [math.hypot(s[0], s[1]) for s in segs]
        accs = [_dir_limit(s[0], s[1], acc) for s in segs]
        junc = [0.0] * (n + 1)
        for i in range(1, n):
            (ax, ay, av), (bx, by, bv) = segs[i - 1], segs[i]
            cos = (ax * bx + ay * by) / (lens[i - 1] * lens[i])
            junc[i] = min(av, bv) * max(cos, 0.0)
        for i in range(n - 1, 0, -1):  # backward: must be able to stop in time
            junc[i] = min(junc[i], math.sqrt(junc[i + 1] ** 2 + 2 * accs[i] * lens[i]))
        for i in range(1, n):  # forward: can only gain so much speed
            junc[i] = min(junc[i], math.sqrt(junc[i - 1] ** 2 + 2 * accs[i - 1] * lens[i - 1]))
        for i, (_, _, v) in enumerate(segs):
            self.seconds += _seg_time(lens[i], junc[i], junc[i + 1], v, accs[i])


def _flush(clock: _Clock, chain: list[tuple[float, float, float]]) -> None:
    clock.chain(chain)
    chain.clear()


def _moves_time(
    clock: _Clock,
    moves: Iterable[Move],
    pos: Pt,
    rapid: tuple[float, float],
    chain: list[tuple[float, float, float]],
) -> Pt:
    for m in moves:
        dx, dy = m.x - pos.x, m.y - pos.y
        if m.feed is None:
            _flush(clock, chain)
            clock.single(dx, dy, _dir_limit(dx, dy, rapid) / 60.0)
        else:
            chain.append((dx, dy, m.feed / 60.0))
        pos = Pt(m.x, m.y)
    return pos


def _raster_time(clock: _Clock, rr: RasterRows, pos: Pt, rapid: tuple[float, float]) -> Pt:
    t, f, ov = rr.transform, rr.feed / 60.0, rr.overscan_mm
    for row in rr.rows():
        n = len(row.x0)
        if n == 0:
            continue
        d = -1.0 if row.reverse else 1.0
        start = float(row.x1[n - 1] if row.reverse else row.x0[0])
        end = float(row.x0[0] if row.reverse else row.x1[n - 1])
        a = apply(t, Pt(start - d * ov, row.y))
        b = apply(t, Pt(end + d * ov, row.y))
        dx, dy = a.x - pos.x, a.y - pos.y
        clock.single(dx, dy, _dir_limit(dx, dy, rapid) / 60.0)
        clock.single(b.x - a.x, b.y - a.y, f)
        pos = b
    return pos


def estimate_seconds(toolpaths: Sequence[Toolpath], machine: MachineProfile | None) -> float:
    """Estimated run time in seconds, starting from (0, 0)."""
    rapid, accel = machine_limits(machine)
    clock = _Clock(accel)
    pos = Pt(0.0, 0.0)
    for tp in toolpaths:
        if isinstance(tp.moves, RasterRows):
            pos = _raster_time(clock, tp.moves, pos, rapid)
        else:
            chain: list[tuple[float, float, float]] = []
            pos = _moves_time(clock, tp.moves, pos, rapid, chain)
            _flush(clock, chain)
    return clock.seconds
