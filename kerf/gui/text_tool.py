"""Text tool: the outline is resolved through Qt's font engine once, on edit, and cached (D5).

``TextShape.outline_d`` holds the result, so loading, planning and emitting never need a font
or Qt. ``retext`` is the only place an outline is (re)computed; every edit of the text, font,
size or alignment goes through it.
"""

from __future__ import annotations

import uuid
from collections.abc import Callable
from typing import Literal

from PySide6.QtCore import QPointF
from PySide6.QtGui import QFontDatabase, QKeyEvent, QMouseEvent
from PySide6.QtWidgets import QInputDialog, QWidget

from kerf.core.document import TextShape
from kerf.gui.tools import DrawContext, Tool
from kerf.qtbridge.fonts import available_families, outline_for

Align = Literal["left", "center", "right"]
DEFAULT_SIZE_MM = 10.0


def default_font() -> tuple[str, str]:
    """A family and style that exist on this machine (``("Sans", "Regular")`` if none do)."""
    families = available_families()
    if not families:
        return "Sans", "Regular"
    family = families[0]
    styles = QFontDatabase.styles(family)
    return family, (styles[0] if styles else "Regular")


def retext(shape: TextShape, **changes: object) -> TextShape:
    """``shape`` with ``changes`` applied and its cached outline recomputed from the font."""
    updated = shape.model_copy(update=changes)
    outline = outline_for(
        updated.text, updated.font_family, updated.font_style, updated.size_mm, updated.align
    )
    return updated.model_copy(update={"outline_d": outline})


def make_text_shape(
    layer_id: str,
    at: QPointF,
    text: str,
    family: str,
    style: str,
    size_mm: float = DEFAULT_SIZE_MM,
    align: Align = "left",
) -> TextShape | None:
    """A text shape with its baseline origin at ``at``; None when the text has no outline."""
    base = TextShape(
        id=uuid.uuid4(),
        layer_id=layer_id,
        text=text,
        font_family=family,
        font_style=style,
        size_mm=size_mm,
        align=align,
        outline_d="",
        transform=(1.0, 0.0, 0.0, 1.0, at.x(), at.y()),
    )
    shape = retext(base)
    return shape if shape.outline_d else None


def ask_text(parent: QWidget | None) -> str | None:
    text, ok = QInputDialog.getMultiLineText(parent, "Text", "Text:")
    return text if ok else None


class TextTool(Tool):
    """Click to place text; the text comes from ``prompt`` (a dialog unless injected)."""

    name = "text"

    def __init__(
        self,
        ctx: DrawContext,
        prompt: Callable[[], str | None] | None = None,
    ) -> None:
        super().__init__(ctx)
        self.prompt = prompt or (lambda: ask_text(ctx.view.window()))
        self.family, self.style = default_font()
        self.size_mm = DEFAULT_SIZE_MM
        self.align: Align = "left"

    def press(self, pos: QPointF, event: QMouseEvent) -> bool:
        if not self.is_left(event):
            return False
        text = self.prompt()
        if not text or not text.strip():
            return True
        shape = make_text_shape(
            self.ctx.layer_id(), pos, text, self.family, self.style, self.size_mm, self.align
        )
        if shape is None:
            return True
        self.ctx.editor.add_shapes([shape], "Add text")
        self.ctx.scene.select_ids({shape.id})
        return True

    def key(self, event: QKeyEvent) -> bool:
        return False
