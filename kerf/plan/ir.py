"""Toolpath intermediate representation shared by planners and the G-code emitter."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Literal
from uuid import UUID


@dataclass(frozen=True, slots=True)
class Move:
    x: float  # mm, machine frame after transforms
    y: float
    power: float  # 0.0..1.0 fraction of S-max; 0 for rapids
    feed: float | None  # mm/min; None = rapid (G0)


@dataclass(frozen=True, slots=True)
class Toolpath:
    layer_id: str
    mode: Literal["line", "fill", "image"]
    laser_on: Literal["M4", "M3"]
    air: bool
    moves: Sequence[Move]  # may be a lazy sequence for raster (bounded memory)


@dataclass(frozen=True, slots=True)
class PlanWarning:
    code: str  # OPEN_PATH_FILL, EMPTY_LAYER, TINY_SEGMENT, OVER_CIRCUMFERENCE ...
    message: str
    shape_id: UUID | None
