"""Toolpath intermediate representation shared by planners and the G-code emitter."""

from __future__ import annotations

from collections.abc import Callable, Iterator, Sequence
from dataclasses import dataclass, field
from typing import Literal
from uuid import UUID

import numpy as np
import numpy.typing as npt

from kerf.core.geometry import IDENTITY, Affine, Pt, Rect, apply, compose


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
    moves: Sequence[Move] | RasterRows  # RasterRows for image layers (A12)


@dataclass(frozen=True, slots=True)
class PlanWarning:
    code: str  # OPEN_PATH_FILL, EMPTY_LAYER, TINY_SEGMENT, OVER_CIRCUMFERENCE ...
    message: str
    shape_id: UUID | None


FloatArray = npt.NDArray[np.float64]


@dataclass(frozen=True, slots=True)
class RasterRow:
    """One scan row of an image layer, in the planner's frame (before ``RasterRows.transform``).

    ``x0[i] < x1[i]`` are burn-run edges in mm, sorted ascending and non-overlapping;
    ``power[i]`` is 0..1. ``reverse`` means the head traverses the row right to left.
    """

    y: float
    x0: FloatArray
    x1: FloatArray
    power: FloatArray
    reverse: bool = False


@dataclass(frozen=True, slots=True)
class RasterRows:
    """Re-iterable, lazy raster toolpath (A12). ``rows()`` yields a fresh iterator each call."""

    rows: Callable[[], Iterator[RasterRow]]
    feed: float  # mm/min, constant across the layer
    overscan_mm: float
    transform: Affine = field(default=IDENTITY)

    def __iter__(self) -> Iterator[RasterRow]:
        return self.rows()

    def map(self, a: Affine) -> RasterRows:
        """Return a copy whose points are mapped by ``a`` after the current transform."""
        return RasterRows(self.rows, self.feed, self.overscan_mm, compose(a, self.transform))

    def moves(self) -> Iterator[Move]:
        """Expand to Moves: rapid to lead-in, S0 overscan, runs (gaps at S0), overscan out."""
        t, f, ov = self.transform, self.feed, self.overscan_mm
        for row in self.rows():
            n = len(row.x0)
            if n == 0:
                continue
            order = range(n - 1, -1, -1) if row.reverse else range(n)
            d = -1.0 if row.reverse else 1.0
            start = float(row.x1[n - 1] if row.reverse else row.x0[0])
            end = float(row.x0[0] if row.reverse else row.x1[n - 1])

            def mv(x: float, p: float, feed: float | None, y: float = row.y) -> Move:
                q = apply(t, Pt(x, y))
                return Move(q.x, q.y, p, feed)

            yield mv(start - d * ov, 0.0, None)
            if ov > 0:
                yield mv(start, 0.0, f)
            cur = start
            for i in order:
                a, b = (
                    (float(row.x1[i]), float(row.x0[i]))
                    if row.reverse
                    else (
                        float(row.x0[i]),
                        float(row.x1[i]),
                    )
                )
                if a != cur:
                    yield mv(a, 0.0, f)
                yield mv(b, float(row.power[i]), f)
                cur = b
            if ov > 0:
                yield mv(end + d * ov, 0.0, f)

    def burn_bounds(self) -> Rect | None:
        """Bounds of burning moves after ``transform`` (iterates rows once)."""
        return self._bounds(0.0)

    def travel_bounds(self) -> Rect | None:
        """Bounds including overscan after ``transform`` (iterates rows once)."""
        return self._bounds(self.overscan_mm)

    def _bounds(self, ov: float) -> Rect | None:
        xs: list[float] = []
        ys: list[float] = []
        for row in self.rows():
            if len(row.x0) == 0:
                continue
            for x in (float(row.x0.min()) - ov, float(row.x1.max()) + ov):
                q = apply(self.transform, Pt(x, row.y))
                xs.append(q.x)
                ys.append(q.y)
            if len(xs) > 4:
                xs[:] = [min(xs), max(xs)]
                ys[:] = [min(ys), max(ys)]
        if not xs:
            return None
        return Rect(min(xs), min(ys), max(xs), max(ys))
