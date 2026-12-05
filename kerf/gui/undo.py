"""Undo/redo: every model edit is a QUndoCommand that wraps a DocumentService call.

Documents are immutable, so a command keeps the before and after snapshots and undo/redo
restore the model exactly (model equality), whatever the edit was.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Sequence
from uuid import UUID

from PySide6.QtGui import QUndoCommand, QUndoStack

from kerf.app.services import DocumentService
from kerf.core.document import Document, Layer, RotarySettings, Shape
from kerf.core.geometry import compose, translate


class EditCommand(QUndoCommand):
    """Run ``op(service)`` (which returns the previous Document) on first redo."""

    def __init__(
        self, service: DocumentService, text: str, op: Callable[[DocumentService], Document]
    ) -> None:
        super().__init__(text)
        self._service = service
        self._op = op
        self._before: Document | None = None
        self._after: Document | None = None

    def redo(self) -> None:
        if self._after is None:
            self._before = self._op(self._service)
            self._after = self._service.document
        else:
            self._service.replace(self._after)

    def undo(self) -> None:
        if self._before is not None:
            self._service.replace(self._before)


class DocumentEditor:
    """The one way the GUI changes the model: builds commands and pushes them on the stack."""

    def __init__(self, service: DocumentService, stack: QUndoStack | None = None) -> None:
        self.service = service
        self.stack = stack if stack is not None else QUndoStack()

    def _push(self, text: str, op: Callable[[DocumentService], Document]) -> None:
        self.stack.push(EditCommand(self.service, text, op))

    def replace_document(self, doc: Document, text: str = "Edit job") -> None:
        """Swap in ``doc`` (e.g. with new job settings) as one undo step."""
        self._push(text, lambda s: s.replace(doc))

    def add_shapes(self, shapes: Iterable[Shape], text: str = "Add shapes") -> None:
        new = list(shapes)
        self._push(text, lambda s: s.add_shapes(new))

    def remove_shapes(self, ids: Iterable[UUID], text: str = "Delete shapes") -> None:
        gone = list(ids)
        self._push(text, lambda s: s.remove_shapes(gone))

    def update_shapes(self, shapes: Iterable[Shape], text: str = "Edit shapes") -> None:
        new = list(shapes)
        self._push(text, lambda s: s.update_shapes(new))

    def move_shapes(self, ids: Sequence[UUID], dx_mm: float, dy_mm: float) -> None:
        """Translate shapes in the machine frame (Y up); locked shapes stay put."""
        wanted = set(ids)

        def op(s: DocumentService) -> Document:
            moved = [
                sh.model_copy(update={"transform": compose(translate(dx_mm, dy_mm), sh.transform)})
                for sh in s.document.shapes
                if sh.id in wanted and not sh.locked
            ]
            return s.update_shapes(moved)

        self._push("Move shapes", op)

    def set_rotary(self, rotary: RotarySettings | None, text: str = "Rotary settings") -> None:
        self._push(text, lambda s: s.set_rotary(rotary))

    def set_layers(self, layers: Iterable[Layer], text: str = "Edit layers") -> None:
        new = list(layers)
        self._push(text, lambda s: s.set_layers(new))

    def add_layers_and_shapes(
        self, layers: Iterable[Layer], shapes: Iterable[Shape], text: str = "Import"
    ) -> None:
        """Append layers, then shapes (which may use them), as one undo step."""
        new_layers, new_shapes = list(layers), list(shapes)

        def op(s: DocumentService) -> Document:
            before = s.set_layers([*s.document.layers, *new_layers])
            s.add_shapes(new_shapes)
            return before

        self._push(text, op)
