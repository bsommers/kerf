"""Text to outline: SVG path data in mm, Y up, from Qt's font engine (research D5)."""

from __future__ import annotations

from typing import Literal

from PySide6.QtGui import QFont, QFontDatabase, QFontMetricsF, QPainterPath

_EM_PX = 200  # shape at a large pixel size so hinting does not distort, then scale to mm
_LINE_SPACING = 1.2


def available_families() -> list[str]:
    return list(QFontDatabase.families())


def _fmt(v: float) -> str:
    text = f"{v:.4f}".rstrip("0").rstrip(".")
    return "0" if text in ("-0", "") else text


def _path_to_d(path: QPainterPath, k: float, dx: float, dy: float) -> str:
    """Serialise ``path`` (Y down) to SVG path data, scaled by ``k``, flipped to Y up."""
    parts: list[str] = []
    n = path.elementCount()
    i = 0
    open_sub = False

    def pt(x: float, y: float) -> str:
        return f"{_fmt(x * k + dx)} {_fmt(-y * k + dy)}"

    while i < n:
        e = path.elementAt(i)
        if e.isMoveTo():
            if open_sub:
                parts.append("Z")
            parts.append(f"M{pt(e.x, e.y)}")
            open_sub = True
            i += 1
        elif e.isLineTo():
            parts.append(f"L{pt(e.x, e.y)}")
            i += 1
        else:  # curve: this element and the next two are control, control, end
            c2, end = path.elementAt(i + 1), path.elementAt(i + 2)
            parts.append(f"C{pt(e.x, e.y)} {pt(c2.x, c2.y)} {pt(end.x, end.y)}")
            i += 3
    if open_sub:
        parts.append("Z")
    return " ".join(parts)


def outline_for(
    text: str,
    family: str,
    style: str,
    size_mm: float,
    align: Literal["left", "center", "right"] = "left",
) -> str:
    """Outline of ``text`` as SVG path ``d`` (mm, Y up).

    The baseline of the first line sits at y=0 and x=0 is the left edge (left), the centre
    (center) or the right edge (right) of each line. Later lines go down (negative y).
    Returns an empty string when the text has no outline (blank or missing glyphs).
    """
    if not size_mm > 0:
        raise ValueError("size_mm must be positive")
    font = QFont(family)
    if style:
        font.setStyleName(style)
    font.setPixelSize(_EM_PX)
    metrics = QFontMetricsF(font)
    k = size_mm / _EM_PX
    pieces: list[str] = []
    for n, line in enumerate(text.split("\n")):
        if not line.strip():
            continue
        width = metrics.horizontalAdvance(line)
        shift = {"left": 0.0, "center": -width / 2, "right": -width}[align]
        path = QPainterPath()
        path.addText(0.0, 0.0, font, line)
        if path.isEmpty():
            continue
        pieces.append(_path_to_d(path, k, shift * k, -n * _LINE_SPACING * size_mm))
    return " ".join(pieces)
