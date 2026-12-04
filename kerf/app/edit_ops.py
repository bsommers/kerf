"""Qt-free editing helpers: new primitives, mirror/align/distribute/group, Bezier paths, layers.

Everything here is pure: it takes shapes or layers and returns new ones. The GUI feeds the
results to ``DocumentEditor`` so each edit is one undoable step.
"""

from __future__ import annotations

import math
import uuid
from collections.abc import Iterable, Sequence
from typing import Literal

from kerf.core.config import LayerPreset
from kerf.core.document import (
    CutSettings,
    EllipseShape,
    ImageShape,
    Layer,
    PolygonShape,
    RectShape,
    Shape,
)
from kerf.core.geometry import Polyline, Pt, Rect, apply, bounds, compose, translate
from kerf.plan.shapes import shape_to_polylines

Align = Literal["left", "hcenter", "right", "bottom", "vcenter", "top"]
Axis = Literal["h", "v"]

MIN_SIZE_MM = 0.05  # drags smaller than this make no shape
LAYER_COLORS = (
    "#e03c3c",
    "#2f7de0",
    "#2fb35a",
    "#e0a02f",
    "#9b4fe0",
    "#2fc4c4",
    "#e0549b",
    "#8a8a8a",
)


# ------------------------------------------------------------------ bounds
def shape_rect(shape: Shape) -> Rect | None:
    """Machine-frame bounding box of ``shape`` (images use their placed box)."""
    if isinstance(shape, ImageShape):
        corners = ((0.0, 0.0), (shape.w_mm, 0.0), (shape.w_mm, shape.h_mm), (0.0, shape.h_mm))
        pts = tuple(apply(shape.transform, Pt(x, y)) for x, y in corners)
        return bounds([Polyline(pts, True)])
    return bounds(shape_to_polylines(shape))


def selection_rect(shapes: Iterable[Shape]) -> Rect | None:
    rects = [r for r in (shape_rect(s) for s in shapes) if r is not None]
    if not rects:
        return None
    return Rect(
        min(r.x0 for r in rects),
        min(r.y0 for r in rects),
        max(r.x1 for r in rects),
        max(r.y1 for r in rects),
    )


def validated(shape: Shape) -> Shape:
    """Re-run model validation on ``shape`` (``model_copy`` skips it); raises ValueError."""
    return type(shape).model_validate(shape.model_dump())


def _moved(shape: Shape, dx: float, dy: float) -> Shape:
    if dx == 0.0 and dy == 0.0:
        return shape
    return shape.model_copy(update={"transform": compose(translate(dx, dy), shape.transform)})


# ------------------------------------------------------------------ arrange
def mirror_shapes(shapes: Sequence[Shape], axis: Axis) -> list[Shape]:
    """Mirror about the selection's centre: ``h`` flips left/right, ``v`` flips top/bottom."""
    movable = [s for s in shapes if not s.locked]
    box = selection_rect(movable)
    if box is None:
        return []
    cx, cy = (box.x0 + box.x1) / 2.0, (box.y0 + box.y1) / 2.0
    if axis == "h":
        flip = (-1.0, 0.0, 0.0, 1.0, 2.0 * cx, 0.0)
    else:
        flip = (1.0, 0.0, 0.0, -1.0, 0.0, 2.0 * cy)
    return [s.model_copy(update={"transform": compose(flip, s.transform)}) for s in movable]


def align_shapes(shapes: Sequence[Shape], how: Align) -> list[Shape]:
    """Align each shape's bounding box to the selection's box."""
    box = selection_rect(shapes)
    if box is None:
        return []
    out: list[Shape] = []
    for s in shapes:
        r = shape_rect(s)
        if r is None or s.locked:
            continue
        dx = dy = 0.0
        if how == "left":
            dx = box.x0 - r.x0
        elif how == "right":
            dx = box.x1 - r.x1
        elif how == "hcenter":
            dx = (box.x0 + box.x1) / 2.0 - (r.x0 + r.x1) / 2.0
        elif how == "bottom":
            dy = box.y0 - r.y0
        elif how == "top":
            dy = box.y1 - r.y1
        else:
            dy = (box.y0 + box.y1) / 2.0 - (r.y0 + r.y1) / 2.0
        out.append(_moved(s, dx, dy))
    return out


def distribute_shapes(shapes: Sequence[Shape], axis: Axis) -> list[Shape]:
    """Equal gaps between bounding boxes along ``axis``; the outermost two stay put."""
    items = [(s, r) for s in shapes if (r := shape_rect(s)) is not None]
    if len(items) < 3:
        return []
    horizontal = axis == "h"

    def lo(r: Rect) -> float:
        return r.x0 if horizontal else r.y0

    def hi(r: Rect) -> float:
        return r.x1 if horizontal else r.y1

    items.sort(key=lambda sr: (lo(sr[1]) + hi(sr[1])) / 2.0)
    first, last = items[0][1], items[-1][1]
    span = hi(last) - lo(first)
    total = sum(hi(r) - lo(r) for _, r in items)
    gap = (span - total) / (len(items) - 1)
    out: list[Shape] = []
    cursor = lo(first)
    for s, r in items:
        shift = cursor - lo(r)
        cursor += (hi(r) - lo(r)) + gap
        if s.locked:
            continue
        out.append(_moved(s, shift if horizontal else 0.0, 0.0 if horizontal else shift))
    return out


def group_shapes(shapes: Sequence[Shape], gid: uuid.UUID | None) -> list[Shape]:
    """Set (or with ``None`` clear) the group id of ``shapes``."""
    return [s.model_copy(update={"group_id": gid}) for s in shapes if s.group_id != gid]


def expand_groups(all_shapes: Sequence[Shape], ids: Iterable[uuid.UUID]) -> set[uuid.UUID]:
    """``ids`` plus every shape that shares a group with one of them."""
    chosen = set(ids)
    groups = {s.group_id for s in all_shapes if s.id in chosen and s.group_id is not None}
    return chosen | {s.id for s in all_shapes if s.group_id in groups}


# ------------------------------------------------------------------ primitives
def make_rect(layer_id: str, a: Pt, b: Pt) -> RectShape | None:
    w, h = abs(b.x - a.x), abs(b.y - a.y)
    if w < MIN_SIZE_MM or h < MIN_SIZE_MM:
        return None
    return RectShape(
        id=uuid.uuid4(),
        layer_id=layer_id,
        w=w,
        h=h,
        transform=(1.0, 0.0, 0.0, 1.0, min(a.x, b.x), min(a.y, b.y)),
    )


def make_ellipse(layer_id: str, a: Pt, b: Pt) -> EllipseShape | None:
    rx, ry = abs(b.x - a.x) / 2.0, abs(b.y - a.y) / 2.0
    if rx < MIN_SIZE_MM / 2 or ry < MIN_SIZE_MM / 2:
        return None
    return EllipseShape(
        id=uuid.uuid4(),
        layer_id=layer_id,
        rx=rx,
        ry=ry,
        transform=(1.0, 0.0, 0.0, 1.0, (a.x + b.x) / 2.0, (a.y + b.y) / 2.0),
    )


def make_polygon(
    layer_id: str, center: Pt, edge: Pt, sides: int, star_ratio: float | None = None
) -> PolygonShape | None:
    radius = math.hypot(edge.x - center.x, edge.y - center.y)
    if radius < MIN_SIZE_MM:
        return None
    return PolygonShape(
        id=uuid.uuid4(),
        layer_id=layer_id,
        sides=sides,
        radius=radius,
        star_inner_ratio=star_ratio,
        transform=(1.0, 0.0, 0.0, 1.0, center.x, center.y),
    )


# ------------------------------------------------------------------ Bezier
BezierNode = tuple[Pt, Pt | None]  # anchor and its outgoing handle (None: a corner)


def _n(v: float) -> str:
    text = f"{v:.4f}".rstrip("0").rstrip(".")
    return "0" if text in ("-0", "") else text


def _p(p: Pt) -> str:
    return f"{_n(p.x)} {_n(p.y)}"


def bezier_path_d(nodes: Sequence[BezierNode], closed: bool = False) -> str:
    """SVG path data through ``nodes``; a node's incoming handle mirrors its outgoing one."""
    if len(nodes) < 2:
        return ""

    def seg(a: BezierNode, b: BezierNode) -> str:
        c1 = a[1]
        c2 = None if b[1] is None else Pt(2 * b[0].x - b[1].x, 2 * b[0].y - b[1].y)
        if c1 is None and c2 is None:
            return f"L{_p(b[0])}"
        return f"C{_p(c1 or a[0])} {_p(c2 or b[0])} {_p(b[0])}"

    parts = [f"M{_p(nodes[0][0])}"]
    parts += [seg(nodes[i], nodes[i + 1]) for i in range(len(nodes) - 1)]
    if closed:
        if nodes[-1][1] is not None or nodes[0][1] is not None:
            parts.append(seg(nodes[-1], nodes[0]))
        parts.append("Z")
    return " ".join(parts)


# ------------------------------------------------------------------ layers
def new_layer(layers: Sequence[Layer]) -> Layer:
    ids = {la.id for la in layers}
    n = len(layers) + 1
    while f"L{n}" in ids:
        n += 1
    return Layer(
        id=f"L{n}",
        name=f"Layer {n}",
        color=LAYER_COLORS[(n - 1) % len(LAYER_COLORS)],
        mode="line",
        settings=CutSettings(speed_mm_min=3000, power_max_pct=50),
    )


def move_layer(layers: Sequence[Layer], index: int, delta: int) -> list[Layer]:
    """Move the layer at ``index`` by ``delta`` places (clamped); order is output order."""
    out = list(layers)
    if not 0 <= index < len(out):
        return out
    target = min(max(index + delta, 0), len(out) - 1)
    out.insert(target, out.pop(index))
    return out


def replace_layer(layers: Sequence[Layer], new: Layer) -> list[Layer]:
    return [new if la.id == new.id else la for la in layers]


def with_preset(layer: Layer, preset: LayerPreset) -> Layer:
    """``layer`` with the preset's settings (mode must match); drops any recipe link."""
    if preset.mode != layer.mode:
        raise ValueError(f"preset {preset.name!r} is for mode {preset.mode!r}, not {layer.mode!r}")
    return layer.model_copy(update={"settings": preset.apply(), "material_recipe_id": None})


def with_recipe(layer: Layer, settings: CutSettings, recipe_id: int) -> Layer:
    return layer.model_copy(
        update={"settings": settings.model_copy(deep=True), "material_recipe_id": recipe_id}
    )


def layer_as_preset(layer: Layer, name: str) -> LayerPreset:
    return LayerPreset(name=name, mode=layer.mode, settings=layer.settings.model_copy(deep=True))


def recipe_operation(layer: Layer) -> str:
    """The material-recipe operation a layer's mode corresponds to."""
    return {"line": "cut", "fill": "fill", "image": "image"}[layer.mode]
