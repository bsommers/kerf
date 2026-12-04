"""Job planner: layers -> toolpaths, then registration/origin shift and rotary transforms."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Literal
from uuid import UUID

import numpy as np
import numpy.typing as npt

from kerf.core.assets import AssetStore
from kerf.core.document import CutSettings, Document, ImageShape, Layer, RotarySettings, Shape
from kerf.core.geometry import IDENTITY, Affine, Polyline, Pt, Rect, apply, scale, translate
from kerf.core.machine import MachineProfile
from kerf.plan.estimate import estimate_seconds, machine_limits
from kerf.plan.ir import Move, PlanWarning, RasterRows, Toolpath
from kerf.plan.line import plan_line
from kerf.plan.shapes import shape_to_polylines


@dataclass(frozen=True, slots=True)
class JobPlan:
    toolpaths: tuple[Toolpath, ...]
    bounds: Rect | None  # burn moves (power > 0)
    travel_bounds: Rect | None  # every move, overscan included
    est_seconds: float
    warnings: tuple[PlanWarning, ...]
    # Set by apply_job_transforms when a rotary feed hit $110/$111 (preflight: FEED_CLAMPED).
    feed_clamped: bool = False


@dataclass(frozen=True, slots=True)
class JobContext:
    origin_mode: Literal["absolute", "user_origin", "current_position"]
    current_wpos: Pt | None
    rotary: RotarySettings | None
    machine: MachineProfile | None = None  # for $110/$111 clamp and accel in the estimate


# ------------------------------------------------------------ mode dispatch
# Lazy imports: fill/raster are separate modules; tests monkeypatch these two seams.


def _run_fill(
    groups: Sequence[Sequence[Polyline]], st: CutSettings
) -> tuple[list[Move], list[PlanWarning]]:
    from kerf.plan.fill import plan_fill  # type: ignore[import-not-found,unused-ignore]

    out: tuple[list[Move], list[PlanWarning]] = plan_fill(groups, st)
    return out


def _run_raster(
    img: npt.NDArray[np.uint8], placement: Affine, w_mm: float, h_mm: float, st: CutSettings
) -> RasterRows:
    from kerf.plan.raster import plan_raster  # type: ignore[import-not-found,unused-ignore]

    out: RasterRows = plan_raster(img, placement, w_mm, h_mm, st)
    return out


def _has_burn(moves: Sequence[Move] | RasterRows) -> bool:
    if isinstance(moves, RasterRows):
        return moves.burn_bounds() is not None
    return any(m.power > 0 for m in moves)


def _plan_layer(
    layer: Layer,
    shapes: Sequence[Shape],
    doc: Document,
    assets: AssetStore,
) -> tuple[list[Toolpath], list[PlanWarning]]:
    st = layer.settings
    warns: list[PlanWarning] = []
    paths: list[Toolpath] = []

    def add(moves: Sequence[Move] | RasterRows, shape_id: UUID | None = None) -> None:
        if _has_burn(moves):
            paths.append(Toolpath(layer.id, layer.mode, st.laser_on, st.air_assist, moves))
        else:
            msg = f"layer {layer.name!r} produces no burn"
            warns.append(PlanWarning("EMPTY_LAYER", msg, shape_id))

    if layer.mode == "line":
        polys = [p for s in shapes for p in shape_to_polylines(s)]
        moves, w = plan_line(polys, st, doc.job.inner_first, doc.job.optimize_order)
        warns.extend(w)
        add(moves)  # plan_line already repeats passes
    elif layer.mode == "fill":
        groups = [g for g in (shape_to_polylines(s) for s in shapes) if g]
        fmoves, w = _run_fill(groups, st)
        warns.extend(w)
        add(fmoves * st.passes)
    else:
        for s in shapes:
            if not isinstance(s, ImageShape):
                continue
            rr = _run_raster(assets.read(s.asset), s.transform, s.w_mm, s.h_mm, st)
            if not _has_burn(rr):
                add(rr, s.id)
                continue
            for _ in range(st.passes):
                add(rr)
    return paths, warns


# ------------------------------------------------------------------ bounds


def _union(a: Rect | None, b: Rect | None) -> Rect | None:
    if a is None:
        return b
    if b is None:
        return a
    return Rect(min(a.x0, b.x0), min(a.y0, b.y0), max(a.x1, b.x1), max(a.y1, b.y1))


def _compute_bounds(toolpaths: Sequence[Toolpath]) -> tuple[Rect | None, Rect | None]:
    burn: Rect | None = None
    travel: Rect | None = None
    pos: Pt | None = None
    for tp in toolpaths:
        if isinstance(tp.moves, RasterRows):
            burn = _union(burn, tp.moves.burn_bounds())
            travel = _union(travel, tp.moves.travel_bounds())
            continue
        for m in tp.moves:
            r = Rect(m.x, m.y, m.x, m.y)
            travel = _union(travel, r)
            if m.power > 0:
                burn = _union(burn, r)
                if pos is not None:
                    burn = _union(burn, Rect(pos.x, pos.y, pos.x, pos.y))
            pos = Pt(m.x, m.y)
    return burn, travel


def _finish(
    toolpaths: Sequence[Toolpath],
    warnings: tuple[PlanWarning, ...],
    machine: MachineProfile | None,
    clamped: bool = False,
) -> JobPlan:
    tps = tuple(toolpaths)
    burn, travel = _compute_bounds(tps)
    return JobPlan(tps, burn, travel, estimate_seconds(tps, machine), warnings, clamped)


def plan_job(doc: Document, assets: AssetStore, machine: MachineProfile) -> JobPlan:
    """Plan every output layer in list order (pure; reads only ``assets``)."""
    toolpaths: list[Toolpath] = []
    warnings: list[PlanWarning] = []
    for layer in doc.layers:
        if not layer.output:
            continue
        shapes = [s for s in doc.shapes if s.layer_id == layer.id]
        tps, w = _plan_layer(layer, shapes, doc, assets)
        toolpaths.extend(tps)
        warnings.extend(w)
    return _finish(toolpaths, tuple(warnings), machine)


# --------------------------------------------------------------- transforms


def _map_toolpath(tp: Toolpath, a: Affine) -> Toolpath:
    if isinstance(tp.moves, RasterRows):
        moves: Sequence[Move] | RasterRows = tp.moves.map(a)
    else:
        moves = [
            Move(q.x, q.y, m.power, m.feed) for m in tp.moves for q in (apply(a, Pt(m.x, m.y)),)
        ]
    return Toolpath(tp.layer_id, tp.mode, tp.laser_on, tp.air, moves)


def _anchor_point(r: Rect, anchor: str) -> Pt:
    v, h = anchor[0], anchor[1]
    x = {"l": r.x0, "c": (r.x0 + r.x1) / 2, "r": r.x1}[h]
    y = {"t": r.y1, "m": (r.y0 + r.y1) / 2, "b": r.y0}[v]
    return Pt(x, y)


def _rotary_pass(
    toolpaths: Sequence[Toolpath], k: float, machine: MachineProfile | None
) -> tuple[list[Toolpath], bool]:
    rate, _ = machine_limits(machine)
    known = machine is not None and bool(machine.probed)
    clamped = False
    pos = Pt(0.0, 0.0)  # surface-space previous point
    out: list[Toolpath] = []
    have_pos = False
    for tp in toolpaths:
        if isinstance(tp.moves, RasterRows):
            out.append(_map_toolpath(tp, scale(1.0, k)))  # rows lie along X: feed unchanged
            continue
        moves: list[Move] = []
        for m in tp.moves:
            feed = m.feed
            if feed is not None and have_pos:
                ds = float(np.hypot(m.x - pos.x, m.y - pos.y))
                dc = float(np.hypot(m.x - pos.x, (m.y - pos.y) * k))
                if ds > 1e-12:
                    feed = feed * dc / ds
                    if known and dc > 1e-12:
                        lim = min(
                            (
                                r * dc / abs(d)
                                for d, r in ((m.x - pos.x, rate[0]), ((m.y - pos.y) * k, rate[1]))
                                if abs(d) > 1e-12
                            ),
                            default=feed,
                        )
                        if feed > lim:
                            feed, clamped = lim, True
            moves.append(Move(m.x, m.y * k, m.power, feed))
            pos, have_pos = Pt(m.x, m.y), True
        out.append(Toolpath(tp.layer_id, tp.mode, tp.laser_on, tp.air, moves))
    return out, clamped


def apply_job_transforms(plan: JobPlan, doc: Document, ctx: JobContext) -> JobPlan:
    """Registration XOR origin shift (A4), then rotary Y/feed scaling (A10); recompute stats."""
    tps: list[Toolpath] = list(plan.toolpaths)
    reg = doc.job.registration
    shift: Affine = IDENTITY
    if reg is not None:
        shift = reg
    elif ctx.origin_mode != "absolute":
        if ctx.origin_mode == "current_position" and ctx.current_wpos is None:
            raise ValueError("current_position origin needs current_wpos (machine position)")
        burn, _ = _compute_bounds(tps)
        if burn is not None:
            ap = _anchor_point(burn, doc.job.anchor)
            if ctx.origin_mode == "user_origin":
                shift = translate(-ap.x, -ap.y)
            else:
                assert ctx.current_wpos is not None
                shift = translate(ctx.current_wpos.x - ap.x, ctx.current_wpos.y - ap.y)
    if shift != IDENTITY:
        tps = [_map_toolpath(tp, shift) for tp in tps]
    clamped = plan.feed_clamped
    rot = ctx.rotary
    if rot is not None and rot.enabled:
        k = -rot.y_scale if rot.y_invert else rot.y_scale
        tps, c = _rotary_pass(tps, k, ctx.machine)
        clamped = clamped or c
    return _finish(tps, plan.warnings, ctx.machine, clamped)
