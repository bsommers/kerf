"""FakeGrbl: an in-process GRBL 1.1 simulator implementing the Transport protocol.

Synchronous and deterministic: ``write`` processes input immediately and queues the replies;
``readline`` pops replies that are due according to the injected clock. Motion takes
``distance / feed * time_scale`` seconds of that clock (``time_scale=0`` means instant motion).
"""

from __future__ import annotations

import math
import random
import re
import threading
import time
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass, field

from kerf.grbl.transport import TransportClosed

BANNER = "Grbl 1.1f ['$' for help]"
RAPID_MM_MIN = 3000.0
PLANNER_FREE = 15
WCO_EVERY = 10

DEFAULT_SETTINGS: dict[int, str] = {
    0: "10", 1: "25", 2: "0", 3: "0", 4: "0", 5: "0", 6: "0",
    10: "1", 11: "0.010", 12: "0.002", 13: "0",
    20: "0", 21: "0", 22: "1", 23: "0", 24: "25", 25: "500", 26: "250", 27: "1",
    30: "1000", 31: "0", 32: "1",
    100: "80", 101: "80", 102: "80", 110: "6000", 111: "6000", 112: "500",
    120: "200", 121: "200", 122: "10", 130: "410", 131: "400", 132: "80",
}  # fmt: skip

_RT_NAMES: dict[int, str] = {
    ord("?"): "STATUS",
    ord("!"): "HOLD",
    ord("~"): "RESUME",
    0x18: "RESET",
    0x84: "SAFETY_DOOR",
    0x85: "JOG_CANCEL",
    0x90: "FEED_100",
    0x91: "FEED_P10",
    0x92: "FEED_M10",
    0x93: "FEED_P1",
    0x94: "FEED_M1",
    0x95: "RAPID_100",
    0x96: "RAPID_50",
    0x97: "RAPID_25",
    0x99: "SPINDLE_100",
    0x9A: "SPINDLE_P10",
    0x9B: "SPINDLE_M10",
    0x9C: "SPINDLE_P1",
    0x9D: "SPINDLE_M1",
    0x9E: "SPINDLE_STOP",
    0x9F: "COOLANT_TOGGLE",
}
_G_KNOWN = {0, 1, 4, 10, 17, 20, 21, 54, 90, 91, 94}
_M_KNOWN = {0, 1, 2, 3, 4, 5, 8, 9, 30}
_LETTERS = set("GMXYZFSIJKPLRNT")
_WORD = re.compile(r"([A-Z])([-+]?(?:\d+\.?\d*|\.\d+))")
_SETTING_WRITE = re.compile(r"\$(\d{1,3})=(-?\d+\.?\d*)")


def _is_realtime(b: int) -> bool:
    return b in _RT_NAMES or 0x80 <= b <= 0xFF


@dataclass(frozen=True, slots=True)
class FakeFaults:
    """Fault injection. ``garble_rate`` uses an RNG seeded with ``seed`` for determinism."""

    drop_after_lines: int | None = None
    error_on_line: int | None = None
    alarm_after_s: float | None = None
    garble_rate: float = 0.0
    stall_s: float = 0.0
    no_banner: bool = False
    seed: int = 0


@dataclass(slots=True)
class _Seg:
    start: tuple[float, float, float]
    end: tuple[float, float, float]
    t0: float
    t1: float
    jog: bool
    power: float = 0.0  # laser power as a 0..1 fraction of $30 while this segment runs


@dataclass(frozen=True, slots=True)
class TraceSeg:
    """One piece of head travel for the Virtual A5: power is 0..1 (0 = rapid, jog or laser off)."""

    x0: float
    y0: float
    x1: float
    y1: float
    power: float


TRACE_CAP = 1_000_000


@dataclass(slots=True)
class _Out:
    due: float
    text: str
    release: int = 0


@dataclass
class _Motion:
    segs: list[_Seg] = field(default_factory=list)


class FakeGrbl:
    def __init__(
        self,
        settings: dict[int, str] | None = None,
        rx_buffer: int = 128,
        time_scale: float = 0.0,
        *,
        faults: FakeFaults | None = None,
        clock: Callable[[], float] = time.monotonic,
        trace_cap: int = TRACE_CAP,
    ) -> None:
        self.trace_cap = max(trace_cap, 1)
        self._trace: list[_Seg] = []
        self._trace_off = 0  # absolute index of _trace[0]; only ever grows
        self.motion_seconds = 0.0  # unscaled time of every planned move (job time at 1x)
        self.settings: dict[int, str] = {**DEFAULT_SETTINGS, **(settings or {})}
        self.rx_buffer = rx_buffer
        self.time_scale = time_scale
        self.faults = faults or FakeFaults()
        self.clock = clock
        self.log: list[str] = []
        self.overflowed = False
        self.overflow_events: list[int] = []
        self._cond = threading.Condition(threading.RLock())
        self._rng = random.Random(self.faults.seed)  # noqa: S311 - deterministic fault injection
        self._open = False
        self._reset_machine()
        self._out: deque[_Out] = deque()
        self._buf = bytearray()
        self._pending = 0
        self._lines = 0

    # ---- Transport protocol -------------------------------------------------

    @property
    def is_open(self) -> bool:
        return self._open

    def open(self) -> None:
        with self._cond:
            self._open = True
            self._out.clear()
            self._buf.clear()
            self._pending = 0
            self._lines = 0
            self._reset_machine()
            self._opened_at = self.clock()
            self._alarm = self.settings.get(22) == "1"
            self._banner()

    def close(self) -> None:
        with self._cond:
            self._open = False
            self._cond.notify_all()

    def write(self, data: bytes) -> None:
        with self._cond:
            if not self._open:
                raise TransportClosed("fake transport is closed")
            self._tick()
            for b in data:
                if _is_realtime(b):
                    self._realtime(b)
                    continue
                self._count_byte()
                if b == 0x0A:
                    line = bytes(self._buf).decode("ascii", errors="replace").rstrip("\r")
                    self._buf.clear()
                    self._line(line)
                    if not self.is_open:
                        break
                else:
                    self._buf.append(b)
            self._cond.notify_all()

    def write_realtime(self, byte: bytes) -> None:
        self.write(byte)

    def readline(self, timeout_s: float) -> str | None:
        deadline = time.monotonic() + max(timeout_s, 0.0)
        with self._cond:
            while True:
                if not self._open:
                    raise TransportClosed("fake transport is closed")
                self._tick()
                if self._out and self._out[0].due <= self.clock():
                    item = self._out.popleft()
                    self._pending = max(0, self._pending - item.release)
                    return item.text
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    return None
                self._cond.wait(min(remaining, 0.01))

    # ---- machine state -------------------------------------------------------

    def _reset_machine(self) -> None:
        self._trace_off += len(self._trace)
        self._trace.clear()
        self._alarm = False
        self._pos = (0.0, 0.0, 0.0)  # position once all segments are done
        self._planned = (0.0, 0.0, 0.0)
        self._wco = (0.0, 0.0, 0.0)
        self._motion = _Motion()
        self._held = False
        self._held_eff = 0.0
        self._held_total = 0.0
        self._hold_polls = 0
        self._feed = 0.0
        self._spindle = 0.0
        self._spindle_on = False
        self._spindle_mode = 3
        self._absolute = True
        self._reports = 0
        self._opened_at = 0.0
        self._alarm_fired = False

    def _eff(self) -> float:
        return self._held_eff if self._held else self.clock() - self._held_total

    def _position(self) -> tuple[float, float, float]:
        eff = self._eff()
        segs = self._motion.segs
        while segs and segs[0].t1 <= eff:
            self._pos = segs.pop(0).end
        if segs and segs[0].t0 <= eff < segs[0].t1:
            s = segs[0]
            f = (eff - s.t0) / (s.t1 - s.t0)
            return (
                s.start[0] + (s.end[0] - s.start[0]) * f,
                s.start[1] + (s.end[1] - s.start[1]) * f,
                s.start[2] + (s.end[2] - s.start[2]) * f,
            )
        return self._pos

    def _stop_motion(self) -> None:
        cur = self._position()
        eff = self._eff()
        queued = self._motion.segs
        unstarted = {id(g) for g in queued if g.t0 >= eff}
        for g in queued:
            if g.t0 < eff < g.t1:  # in progress: the trace now ends where the head stopped
                g.end, g.t1 = cur, eff
        while self._trace and id(self._trace[-1]) in unstarted:
            self._trace.pop()
        self._motion.segs.clear()
        self._pos = self._planned = cur

    def _tick(self) -> None:
        a = self.faults.alarm_after_s
        if a is not None and not self._alarm_fired and self.clock() - self._opened_at >= a:
            self._alarm_fired = True
            self._stop_motion()
            self._alarm = True
            self._emit("ALARM:1")

    # ---- output --------------------------------------------------------------

    def _emit(self, text: str, *, release: int = 0, stall: float = 0.0) -> None:
        if self.faults.garble_rate > 0 and text and self._rng.random() < self.faults.garble_rate:
            i = self._rng.randrange(len(text))
            text = text[:i] + self._rng.choice("#~^%") + text[i + 1 :]
        self._out.append(_Out(self.clock() + stall, text, release))

    def _banner(self) -> None:
        if not self.faults.no_banner:
            self._emit(BANNER)

    def _count_byte(self) -> None:
        before = self._pending
        self._pending += 1
        if self._pending > self.rx_buffer >= before:
            self.overflowed = True
            self.overflow_events.append(self._pending)

    # ---- realtime ------------------------------------------------------------

    def _realtime(self, b: int) -> None:
        self.log.append(f"RT:{_RT_NAMES.get(b, f'0x{b:02X}')}")
        if b == ord("?"):
            self._emit(self._status())
        elif b == ord("!"):
            if not self._held:
                self._held_eff = self._eff()
                self._held = True
                self._hold_polls = 0
        elif b == ord("~"):
            if self._held:
                self._held_total = self.clock() - self._held_eff
                self._held = False
        elif b == 0x18:
            self._soft_reset()
        elif b == 0x85:
            if self._motion.segs and self._motion.segs[0].jog:
                self._stop_motion()
                self._held = False
        elif b == 0x9E:
            self._spindle = 0.0
            self._spindle_on = False

    def _soft_reset(self) -> None:
        moving = bool(self._motion.segs) and not self._held  # reset in a held state: no alarm
        self._stop_motion()
        self._out.clear()
        self._buf.clear()
        self._pending = 0
        self._held = False
        self._held_total = self.clock()  # the effective clock restarts at 0
        for g in reversed(self._trace):  # everything traced so far is now in the past
            if g.t1 <= 0:
                break
            g.t0, g.t1 = min(g.t0, 0.0), min(g.t1, 0.0)
        self._spindle = 0.0
        self._spindle_on = False
        if moving:
            self._alarm = True
            self._emit("ALARM:3")
        self._banner()

    def _state_text(self) -> str:
        if self._alarm:
            return "Alarm"
        if self._held:
            sub = 0 if self._hold_polls == 0 else 1
            self._hold_polls += 1
            return f"Hold:{sub}"
        if self._motion.segs:
            return "Jog" if self._motion.segs[0].jog else "Run"
        return "Idle"

    def _status(self) -> str:
        pos = self._position()
        state = self._state_text()
        moving = bool(self._motion.segs) and not self._held
        feed = self._feed if moving else 0.0
        spindle = self._spindle if self._spindle_on else 0.0
        rx_free = max(0, self.rx_buffer - self._pending)
        parts = [
            state,
            f"MPos:{pos[0]:.3f},{pos[1]:.3f},{pos[2]:.3f}",
            f"FS:{feed:g},{spindle:g}",
            f"Bf:{PLANNER_FREE},{rx_free}",
        ]
        if self._reports % WCO_EVERY == 0:
            w = self._wco
            parts.append(f"WCO:{w[0]:.3f},{w[1]:.3f},{w[2]:.3f}")
        self._reports += 1
        return "<" + "|".join(parts) + ">"

    # ---- lines ---------------------------------------------------------------

    def _line(self, raw: str) -> None:
        self.log.append(raw)
        self._lines += 1
        cost = len(raw.encode("ascii", errors="replace")) + 1
        stall = self.faults.stall_s
        n = self._lines
        replies = ["error:20"] if self.faults.error_on_line == n else self._execute(raw)
        for i, text in enumerate(replies):
            last = i == len(replies) - 1
            self._emit(text, release=cost if last else 0, stall=stall)
        if self.faults.drop_after_lines is not None and n >= self.faults.drop_after_lines:
            self._open = False
            self._out.clear()

    def _execute(self, raw: str) -> list[str]:
        text = re.sub(r"\([^)]*\)|;.*", "", raw).upper().replace(" ", "").replace("\t", "")
        if not text:
            return ["ok"]
        if text.startswith("$"):
            return self._system(text)
        return self._gcode(text, jog=False)

    def _system(self, text: str) -> list[str]:
        if text == "$$":
            return [f"${k}={v}" for k, v in sorted(self.settings.items())] + ["ok"]
        if text == "$I":
            return ["[VER:1.1f.fake:]", f"[OPT:V,{PLANNER_FREE},{self.rx_buffer}]", "ok"]
        if text == "$G":
            m = "M3" if self._spindle_on else "M5"
            gc = (
                f"[GC:G0 G54 G17 G21 {'G90' if self._absolute else 'G91'} G94 {m} M9 T0 "
                f"F{self._feed:g} S{self._spindle:g}]"
            )
            return [gc, "ok"]
        if text == "$X":
            self._alarm = False
            return ["ok"]
        if text == "$H":
            if self.settings.get(22) == "0":
                return ["error:5"]
            self._stop_motion()
            self._pos = self._planned = (0.0, 0.0, 0.0)
            self._alarm = False
            return ["ok"]
        if text.startswith("$J="):
            return self._jog(text[3:])
        if sw := _SETTING_WRITE.fullmatch(text):
            self.settings[int(sw.group(1))] = sw.group(2)
            return ["ok"]
        return ["error:3"]

    def _jog(self, body: str) -> list[str]:
        if self._alarm or self._held:
            return ["error:8"]
        if self._motion.segs and not self._motion.segs[0].jog:
            return ["error:8"]
        return self._gcode(body, jog=True)

    def _gcode(self, text: str, *, jog: bool) -> list[str]:
        if self._alarm:
            return ["error:9"]
        words = [(m.group(1), float(m.group(2))) for m in _WORD.finditer(text)]
        if sum(len(m.group(0)) for m in _WORD.finditer(text)) != len(text):
            return ["error:20"]
        for letter, val in words:
            if letter not in _LETTERS:
                return ["error:20"]
            if letter == "G" and int(val) not in _G_KNOWN:
                return ["error:20"]
            if letter == "M" and int(val) not in _M_KNOWN:
                return ["error:20"]
        absolute = self._absolute
        rapid = False
        has_motion = False
        is_g10 = False
        axes: dict[str, float] = {}
        for letter, val in words:
            if letter == "G":
                g = int(val)
                absolute = True if g == 90 else False if g == 91 else absolute
                if g == 0:
                    rapid, has_motion = True, True
                elif g == 1:
                    rapid, has_motion = False, True
                elif g == 10:
                    is_g10 = True
            elif letter in "XYZ":
                axes[letter] = val
            elif letter == "F":
                self._feed = val
            elif letter == "S":
                self._spindle = val
            elif letter == "M":
                m = int(val)
                if m in (3, 4):
                    self._spindle_on = True
                    self._spindle_mode = m
                elif m == 5:
                    self._spindle_on = False
        if jog:
            if self._feed <= 0 or not axes:
                return ["error:22" if self._feed <= 0 else "error:3"]
            rapid, has_motion = False, True
        else:
            self._absolute = absolute
        if is_g10:
            vals = dict(words)
            if vals.get("L") != 20 or vals.get("P") != 1:
                return ["error:3"]
            w = list(self._wco)
            for i, ax in enumerate("XYZ"):
                if ax in axes:
                    w[i] = self._planned[i] - axes[ax]
            self._wco = (w[0], w[1], w[2])
            return ["ok"]
        if has_motion and axes:
            if not rapid and self._feed <= 0:
                return ["error:22"]
            self._move(axes, absolute, RAPID_MM_MIN if rapid else self._feed, jog, rapid)
        return ["ok"]

    def _burn_power(self, *, rapid: bool, jog: bool) -> float:
        """0..1 laser power for a move. M3 and M4 both burn only while moving; in laser mode
        ($32=1) the laser is off during G0 rapids, otherwise it follows the spindle."""
        if jog or not self._spindle_on:
            return 0.0
        if rapid and self.settings.get(32) == "1":
            return 0.0
        smax = float(self.settings.get(30, "1000") or 0)
        return min(max(self._spindle / smax, 0.0), 1.0) if smax > 0 else 0.0

    def _move(
        self,
        axes: dict[str, float],
        absolute: bool,
        feed: float,
        jog: bool,
        rapid: bool = False,
    ) -> None:
        cur = self._planned
        tgt = list(cur)
        for i, ax in enumerate("XYZ"):
            if ax in axes:
                tgt[i] = axes[ax] if absolute else cur[i] + axes[ax]
        end = (tgt[0], tgt[1], tgt[2])
        dist = math.dist(cur, end)
        self._planned = end
        self.motion_seconds += dist / (feed / 60.0)
        dur = dist / (feed / 60.0) * self.time_scale
        power = self._burn_power(rapid=rapid, jog=jog)
        eff = self._eff()
        if dur <= 0 or self.time_scale <= 0:
            seg = _Seg(cur, end, eff, eff, jog, power)
            if not self._motion.segs:
                self._pos = end
            else:
                self._motion.segs.append(seg)
            self._record(seg)
            return
        segs = self._motion.segs
        t0 = max(eff, segs[-1].t1) if segs else eff
        seg = _Seg(cur, end, t0, t0 + dur, jog, power)
        segs.append(seg)
        self._record(seg)

    def _record(self, seg: _Seg) -> None:
        self._trace.append(seg)
        extra = len(self._trace) - self.trace_cap
        if extra > 0 and extra >= max(self.trace_cap // 8, 1):  # drop in chunks, not one by one
            del self._trace[:extra]
            self._trace_off += extra

    # ---- Virtual A5 support: live trace, head and speed ---------------------------------

    def set_time_scale(self, scale: float) -> None:
        """Change the speed mid-job: remaining time of queued and running segments rescales."""
        scale = max(float(scale), 0.0)
        with self._cond:
            old = self.time_scale
            eff = self._eff()
            self.time_scale = scale
            if old > 0 and scale != old:
                k = scale / old
                for seg in self._trace:
                    if seg.t1 > eff:
                        seg.t0 = eff + (seg.t0 - eff) * k
                        seg.t1 = eff + (seg.t1 - eff) * k
            self._cond.notify_all()

    def motion_state(self) -> str:
        """Machine state word (Idle, Run, Jog, Hold, Alarm) without side effects."""
        with self._cond:
            if self._alarm:
                return "Alarm"
            if self._held:
                return "Hold"
            self._position()
            if self._motion.segs:
                return "Jog" if self._motion.segs[0].jog else "Run"
            return "Idle"

    def head(self) -> tuple[float, float, float, float]:
        """Current head position (machine coordinates) and laser power as a 0..1 fraction."""
        with self._cond:
            x, y, z = self._position()
            power = 0.0
            if not self._held and self._motion.segs:
                power = self._motion.segs[0].power
            return (x, y, z, power)

    def trace_since(self, index: int, limit: int | None = None) -> tuple[int, list[TraceSeg]]:
        """Segments that have started, from absolute ``index``. The running one is clipped to the
        head and returned again next time (the returned index points at it)."""
        with self._cond:
            eff = self._eff()
            self._position()
            i = max(index, self._trace_off) - self._trace_off
            out: list[TraceSeg] = []
            n = len(self._trace)
            while i < n and (limit is None or len(out) < limit):
                g = self._trace[i]
                if g.t0 > eff:
                    break
                if g.t1 <= eff:
                    out.append(TraceSeg(g.start[0], g.start[1], g.end[0], g.end[1], g.power))
                    i += 1
                    continue
                f = (eff - g.t0) / (g.t1 - g.t0)
                ex = g.start[0] + (g.end[0] - g.start[0]) * f
                ey = g.start[1] + (g.end[1] - g.start[1]) * f
                out.append(TraceSeg(g.start[0], g.start[1], ex, ey, g.power))
                break
            return (self._trace_off + i, out)
