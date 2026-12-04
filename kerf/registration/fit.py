"""Fit a registration transform from document points to captured machine points.

The fit maps design (document) coordinates to machine (work) coordinates in mm.
Translate (1 point), rigid (Kabsch with det = +1, so reflections are never
produced) and similarity (Umeyama) modes are supported. Collinear points are
valid; only coincident points closer than ``_MIN_SEPARATION_MM`` are rejected.
"""

from __future__ import annotations

import math
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Literal

import numpy as np
from numpy.typing import NDArray

from kerf.core.errors import KerfError
from kerf.core.geometry import Affine, Pt

FitMode = Literal["translate", "rigid", "similarity"]

_MIN_SEPARATION_MM: float = 0.5


class RegistrationError(KerfError, ValueError):
    """Registration points cannot produce a valid fit. `.reason` is a stable code."""

    def __init__(self, reason: str, message: str | None = None) -> None:
        self.reason = reason
        super().__init__(message or reason)


@dataclass(frozen=True)
class Fit:
    transform: Affine
    residual_rms_mm: float
    max_err_mm: float
    mode: FitMode


def _validate(design: Sequence[Pt], machine: Sequence[Pt]) -> None:
    if len(design) == 0 or len(machine) == 0:
        raise RegistrationError("empty", "no registration points")
    if len(design) != len(machine):
        raise RegistrationError(
            "length_mismatch",
            f"{len(design)} design points but {len(machine)} machine points",
        )
    for pts in (design, machine):
        for p in pts:
            if not (math.isfinite(p.x) and math.isfinite(p.y)):
                raise RegistrationError("non_finite", "registration point is not finite")
    _check_separation(design, "coincident_design")
    _check_separation(machine, "coincident_machine")


def _check_separation(pts: Sequence[Pt], reason: str) -> None:
    for i, p in enumerate(pts):
        for q in pts[i + 1 :]:
            if math.dist((p.x, p.y), (q.x, q.y)) < _MIN_SEPARATION_MM:
                raise RegistrationError(
                    reason, f"points closer than {_MIN_SEPARATION_MM} mm are coincident"
                )


def _umeyama(
    src: NDArray[np.float64], dst: NDArray[np.float64], with_scale: bool
) -> tuple[float, NDArray[np.float64], NDArray[np.float64]]:
    """Return (scale, rotation, translation) minimising |dst - (s R src + t)|, det(R) = +1."""
    n = src.shape[0]
    mu_s = src.mean(axis=0)
    mu_d = dst.mean(axis=0)
    xs = src - mu_s
    xd = dst - mu_d
    cov = xd.T @ xs / n
    u, sv, vt = np.linalg.svd(cov)
    sign = float(np.sign(np.linalg.det(u) * np.linalg.det(vt)))
    dmat = np.diag([1.0, sign if sign != 0.0 else 1.0])
    rot = u @ dmat @ vt
    if with_scale:
        var_s = float((xs * xs).sum() / n)
        scale = float(np.trace(np.diag(sv) @ dmat) / var_s)
    else:
        scale = 1.0
    trans = mu_d - scale * (rot @ mu_s)
    return scale, rot, trans


def fit_points(
    design: Sequence[Pt],
    machine: Sequence[Pt],
    mode: FitMode | None = None,
    scale_bounds: tuple[float, float] = (0.9, 1.1),
) -> Fit:
    """Fit design -> machine. ``mode=None`` picks translate for 1 point, rigid otherwise."""
    _validate(design, machine)
    n = len(design)
    if mode is None:
        mode = "translate" if n == 1 else "rigid"
    if mode != "translate" and n < 2:
        raise RegistrationError("too_few_points", f"{mode} fit needs at least 2 points")

    src = np.array([[p.x, p.y] for p in design], dtype=np.float64)
    dst = np.array([[p.x, p.y] for p in machine], dtype=np.float64)

    if mode == "translate":
        scale = 1.0
        rot = np.eye(2)
        trans = (dst - src).mean(axis=0)
    else:
        scale, rot, trans = _umeyama(src, dst, with_scale=mode == "similarity")
        if mode == "similarity":
            lo, hi = scale_bounds
            if not (lo <= scale <= hi):
                raise RegistrationError(
                    "scale_out_of_bounds",
                    f"similarity scale {scale:.4f} outside [{lo}, {hi}]",
                )

    mat = scale * rot
    transform: Affine = (
        float(mat[0, 0]),
        float(mat[1, 0]),
        float(mat[0, 1]),
        float(mat[1, 1]),
        float(trans[0]),
        float(trans[1]),
    )
    mapped = src @ mat.T + trans
    errs = np.linalg.norm(mapped - dst, axis=1)
    return Fit(
        transform=transform,
        residual_rms_mm=float(math.sqrt(float((errs * errs).mean()))),
        max_err_mm=float(errs.max()),
        mode=mode,
    )
