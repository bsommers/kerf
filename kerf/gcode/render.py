"""Headless preview: render parsed moves to a PNG with Pillow (A17). No Qt."""

from __future__ import annotations

import math
from collections.abc import Iterable
from pathlib import Path

from PIL import Image, ImageDraw

from kerf.core.geometry import Rect
from kerf.plan.ir import Move

MAX_PIXELS = 50_000_000

_BG = (255, 255, 255)
_BED = (200, 200, 200)
_RAPID = (190, 215, 255)


def _burn_colour(power: float) -> tuple[int, int, int]:
    v = round(200 * (1.0 - min(max(power, 0.0), 1.0)))
    return (v, 0, 0)


def render_preview(moves: Iterable[Move], bed: Rect, px_per_mm: float) -> Image.Image:
    """Draw the bed outline, rapids (pale blue) and burns (red to black with power).

    Machine +Y points up in the image. The image is ``bed`` scaled by ``px_per_mm``.
    """
    if not (math.isfinite(px_per_mm) and px_per_mm > 0):
        raise ValueError("px_per_mm must be positive")
    w = max(1, int(bed.width * px_per_mm))
    h = max(1, int(bed.height * px_per_mm))
    if w * h > MAX_PIXELS:
        raise ValueError(f"preview {w}x{h} px is too large; lower px_per_mm")
    img = Image.new("RGB", (w, h), _BG)
    draw = ImageDraw.Draw(img)
    draw.rectangle((0, 0, w - 1, h - 1), outline=_BED)

    def pt(m: Move) -> tuple[float, float]:
        return ((m.x - bed.x0) * px_per_mm, h - 1 - (m.y - bed.y0) * px_per_mm)

    prev: tuple[float, float] | None = None
    rapids: list[tuple[tuple[float, float], tuple[float, float]]] = []
    burns: list[tuple[tuple[float, float], tuple[float, float], float]] = []
    for m in moves:
        p = pt(m)
        if prev is not None and p != prev:
            if m.power > 0:
                burns.append((prev, p, m.power))
            else:
                rapids.append((prev, p))
        prev = p
    for a, b in rapids:
        draw.line((a, b), fill=_RAPID, width=1)
    for a, b, power in sorted(burns, key=lambda t: t[2]):  # stronger burns on top
        draw.line((a, b), fill=_burn_colour(power), width=1)
    return img


def save_preview(moves: Iterable[Move], bed: Rect, px_per_mm: float, out: Path) -> None:
    """Render and write a PNG (deterministic encoder settings)."""
    render_preview(moves, bed, px_per_mm).save(Path(out), format="PNG", optimize=False)
