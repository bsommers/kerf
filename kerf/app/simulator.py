"""Virtual A5 (dry-run simulator) logic that needs no Qt: speeds, trace pulling, status text."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Protocol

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
