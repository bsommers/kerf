"""Virtual A5 (dry-run simulator) logic that needs no Qt: speeds, trace pulling, status text."""

from __future__ import annotations

import io
import math
from dataclasses import dataclass
from typing import Protocol

from PIL import Image, ImageDraw

from kerf.core.geometry import Rect
from kerf.gcode.render import _BED, _BG, _RAPID, MAX_PIXELS, _burn_colour
from kerf.grbl.fake import TraceSeg

# A5 has no homing switches, so the simulator starts without the homing alarm.
VIRTUAL_URL = "fake://?time_scale=1&homing=0"
SPEEDS: tuple[int, ...] = (1, 2, 5, 10, 25, 50, 100)
MAX_PER_TICK = 4000  # segments pulled per timer tick, so a fast job cannot stall the GUI


class SimSource(Protocol):
    """What the window needs from FakeGrbl."""

    def trace_since(self, index: int, limit: int | None = None) -> tuple[int, list[TraceSeg]]: ...

    def head(self) -> tuple[float, float, float, float]: ...

    def motion_state(self) -> str: ...

    def set_time_scale(self, scale: float) -> None: ...


def time_scale_for(speed: int) -> float:
    """FakeGrbl ``time_scale`` for an Nx playback speed."""
    return 1.0 / max(speed, 1)


@dataclass(frozen=True, slots=True)
class SimFrame:
    segs: list[TraceSeg]
    x: float
    y: float
    power: float
    state: str


class TracePuller:
    """Incremental, bounded reads of a fake's trace."""

    def __init__(self, source: SimSource, limit: int = MAX_PER_TICK) -> None:
        self.source = source
        self.limit = limit
        self.index = 0

    def skip_to_now(self) -> None:
        """Forget the existing trace (Clear trail): pull everything up to the present."""
        while True:
            nxt, segs = self.source.trace_since(self.index, self.limit)
            self.index = nxt
            if len(segs) < self.limit:
                return

    def pull(self) -> SimFrame:
        self.index, segs = self.source.trace_since(self.index, self.limit)
        x, y, _z, power = self.source.head()
        return SimFrame(segs, x, y, power, self.source.motion_state())


def status_texts(frame: SimFrame | None) -> tuple[str, str, str]:
    """(position, state, power) label texts."""
    if frame is None:
        return ("X -  Y -", "Not attached", "Power -")
    return (f"X {frame.x:.1f}  Y {frame.y:.1f} mm", frame.state, f"Power {frame.power * 100:.0f}%")


# ----------------------------------------------------------------- headless runs (kerf simulate)

MAX_SPEED = 1000.0  # CLI playback multiplier limit
MAX_PNG_PX_PER_MM = 10.0


@dataclass(slots=True)
class SimStats:
    """Totals over the segments the simulator executed (power 0..1; 0 means rapid or laser off)."""

    segments: int = 0
    burn_mm: float = 0.0
    travel_mm: float = 0.0
    max_power: float = 0.0

    def add(self, segs: list[TraceSeg]) -> None:
        for g in segs:
            n = math.hypot(g.x1 - g.x0, g.y1 - g.y0)
            self.segments += 1
            if g.power > 0:
                self.burn_mm += n
                self.max_power = max(self.max_power, g.power)
            else:
                self.travel_mm += n


def trace_stats(segs: list[TraceSeg]) -> SimStats:
    stats = SimStats()
    stats.add(segs)
    return stats


def check_speed(speed: float | None, instant: bool) -> float:
    """Playback multiplier for ``kerf simulate``; 0 means instant. Raises ValueError."""
    if instant:
        if speed is not None:
            raise ValueError("--speed and --instant are mutually exclusive")
        return 0.0
    value = 100.0 if speed is None else speed
    if not (math.isfinite(value) and 0 < value <= MAX_SPEED):
        raise ValueError(f"--speed must be greater than 0 and at most {MAX_SPEED:g}")
    return value


def fake_url(speed: float) -> str:
    """Simulator URL for a playback speed (0 = instant)."""
    scale = 0.0 if speed <= 0 else 1.0 / speed
    return f"fake://?time_scale={scale!r}&homing=0"


class TraceRecorder:
    """Accumulates stats (and optionally a PNG) from a fake's trace, bounded in memory."""

    def __init__(self, source: SimSource, bed: Rect | None = None, px_per_mm: float = 2.0) -> None:
        self.source = source
        self.stats = SimStats()
        self.index = 0
        self.truncated = False  # the fake's trace cap dropped segments before we read them
        self.bed = bed
        self.px = px_per_mm
        self.image: Image.Image | None = None
        self._draw: ImageDraw.ImageDraw | None = None
        self._h = 0
        if bed is not None:
            w = max(1, int(bed.width * px_per_mm))
            self._h = max(1, int(bed.height * px_per_mm))
            if w * self._h > MAX_PIXELS:
                raise ValueError(f"image {w}x{self._h} px is too large; lower --px-per-mm")
            self.image = Image.new("RGB", (w, self._h), _BG)
            self._draw = ImageDraw.Draw(self.image)
            self._draw.rectangle((0, 0, w - 1, self._h - 1), outline=_BED)

    def pull(self) -> int:
        """Read every finished segment so far (the running one is clipped, so it is skipped)."""
        total = 0
        while True:
            nxt, segs = self.source.trace_since(self.index, MAX_PER_TICK)
            if nxt - self.index > len(segs):
                self.truncated = True
            # The index stops at a running segment, so fewer indices than segments means the
            # last one is only partly drawn: leave it for the next read.
            done = len(segs) if nxt - self.index >= len(segs) else len(segs) - 1
            fin = segs[:done]
            self.index = nxt
            self.stats.add(fin)
            self._paint(fin)
            total += len(fin)
            if len(segs) < MAX_PER_TICK:
                return total

    def _paint(self, segs: list[TraceSeg]) -> None:
        if self._draw is None or self.bed is None:
            return
        bed, k, h = self.bed, self.px, self._h

        def pt(x: float, y: float) -> tuple[float, float]:
            return ((x - bed.x0) * k, h - 1 - (y - bed.y0) * k)

        for g in segs:
            a, b = pt(g.x0, g.y0), pt(g.x1, g.y1)
            if a == b:
                continue
            self._draw.line((a, b), fill=_burn_colour(g.power) if g.power > 0 else _RAPID)

    def png_bytes(self) -> bytes:
        if self.image is None:
            raise ValueError("no image was requested")
        buf = io.BytesIO()
        self.image.save(buf, format="PNG", optimize=False)
        return buf.getvalue()
