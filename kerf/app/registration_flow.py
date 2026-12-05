"""Qt-free logic behind the registration dialog.

Pick design points (snapped to shape vertices), pair each with a captured machine position
(the live work position, or a click on the camera picture mapped through the stored lens and
bed alignment), solve, and apply the fit to ``job.registration`` (plus the work offset it was
captured under, so a later offset change blocks the job: REGISTRATION_STALE).
"""

from __future__ import annotations

import math
from collections.abc import Iterable, Sequence
from typing import Final

import numpy as np

from kerf.core.camera import CameraCalibration
from kerf.core.document import Document, Shape
from kerf.core.errors import KerfError
from kerf.core.geometry import Pt
from kerf.plan.shapes import shape_to_polylines
from kerf.registration.fit import Fit, FitMode, RegistrationError, fit_points
from kerf.registration.points import MAX_POINTS
from kerf.vision.align import apply_h
from kerf.vision.lens import undistort_points

SNAP_RADIUS_MM: Final[float] = 2.0
MAX_VERTICES: Final[int] = 20000
_DEDUP_MM: Final[float] = 1e-6


def shape_vertices(shapes: Iterable[Shape]) -> list[Pt]:
    """Vertices of every shape in the machine frame (transforms applied), deduplicated."""
    seen: set[tuple[int, int]] = set()
    out: list[Pt] = []
    for s in shapes:
        for poly in shape_to_polylines(s):
            for p in poly.pts:
                key = (round(p.x / 1e-4), round(p.y / 1e-4))
                if key in seen:
                    continue
                seen.add(key)
                out.append(p)
                if len(out) >= MAX_VERTICES:
                    return out
    return out


def snap_to_vertex(
    pt: Pt, vertices: Sequence[Pt], radius_mm: float = SNAP_RADIUS_MM
) -> tuple[Pt, bool]:
    """The nearest vertex within ``radius_mm`` of ``pt`` (and True), else ``pt`` unchanged."""
    best: Pt | None = None
    best_d = radius_mm
    for v in vertices:
        d = math.dist((pt.x, pt.y), (v.x, v.y))
        if d <= best_d:
            best, best_d = v, d
    return (best, True) if best is not None else (pt, False)


def pixel_to_bed(
    cal: CameraCalibration,
    setup: str,
    px: Pt,
    frame_size: tuple[int, int] | None = None,
) -> Pt:
    """Map a raw camera pixel to bed mm through the stored lens and ``setup`` alignment."""
    al = cal.alignments.get(setup)
    if al is None:
        raise KerfError(f"the camera is not aligned for setup '{setup}'; run the camera wizard")
    if not (math.isfinite(px.x) and math.isfinite(px.y)):
        raise KerfError("pixel position is not finite")
    lens = cal.lens
    if lens is not None and frame_size is not None and frame_size != (lens.image_w, lens.image_h):
        raise KerfError("frame size differs from the lens calibration; recalibrate the lens")
    pts = undistort_points(np.array([[px.x, px.y]], dtype=np.float64), lens)
    out = apply_h(np.array(al.H, dtype=np.float64), pts)
    x, y = float(out[0, 0]), float(out[0, 1])
    if not (math.isfinite(x) and math.isfinite(y)):
        raise KerfError("pixel maps outside the bed")
    return Pt(x, y)


def apply_registration(doc: Document, fit: Fit, wco: Pt | None) -> Document:
    """``doc`` with ``job.registration`` set (and the work offset it was captured under)."""
    update: dict[str, object] = {
        "registration": fit.transform,
        "registration_wco": (wco.x, wco.y) if wco is not None else None,
    }
    return doc.model_copy(update={"job": doc.job.model_copy(update=update)})


def clear_registration(doc: Document) -> Document:
    update: dict[str, object] = {"registration": None, "registration_wco": None}
    return doc.model_copy(update={"job": doc.job.model_copy(update=update)})


class RegistrationDraft:
    """Design/machine point pairs collected so far, and the fit they give."""

    def __init__(self) -> None:
        self.design: list[Pt] = []
        self.machine: list[Pt] = []
        self.wco: Pt | None = None
        self.fit: Fit | None = None

    def __len__(self) -> int:
        return len(self.design)

    def add(self, design: Pt, machine: Pt, wco: Pt | None = None) -> None:
        for p in (design, machine):
            if not (math.isfinite(p.x) and math.isfinite(p.y)):
                raise RegistrationError("non_finite", "registration point is not finite")
        if len(self.design) >= MAX_POINTS:
            raise RegistrationError("too_many_points", f"at most {MAX_POINTS} points")
        if wco is not None:
            if self.wco is not None and (
                abs(self.wco.x - wco.x) > 1e-6 or abs(self.wco.y - wco.y) > 1e-6
            ):
                raise RegistrationError(
                    "offset_changed", "the work offset changed while capturing; start over"
                )
            self.wco = wco
        self.design.append(design)
        self.machine.append(machine)
        self.fit = None

    def remove_last(self) -> None:
        if self.design:
            self.design.pop()
            self.machine.pop()
            self.fit = None
            if not self.design:
                self.wco = None

    def clear(self) -> None:
        self.design.clear()
        self.machine.clear()
        self.wco = None
        self.fit = None

    def solve(self, mode: FitMode | None = None) -> Fit:
        self.fit = fit_points(self.design, self.machine, mode)
        return self.fit

    def apply(self, doc: Document) -> Document:
        if self.fit is None:
            raise RegistrationError("not_solved", "solve the registration first")
        return apply_registration(doc, self.fit, self.wco)
