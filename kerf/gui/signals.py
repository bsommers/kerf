"""Qt signals that bridge Qt-free app state (DocumentService, display unit) to widgets."""

from __future__ import annotations

from PySide6.QtCore import QObject, Signal

from kerf.app.services import DocumentService
from kerf.core.document import Document
from kerf.core.units import Unit


class GuiSignals(QObject):
    """``document_changed(old, new)`` mirrors the service callback; ``unit_changed(Unit)``."""

    document_changed = Signal(object, object)
    unit_changed = Signal(object)

    def __init__(self, service: DocumentService, unit: Unit) -> None:
        super().__init__()
        self._unit = unit
        self._off = service.subscribe(self._on_change)

    def _on_change(self, old: Document, new: Document) -> None:
        self.document_changed.emit(old, new)

    @property
    def unit(self) -> Unit:
        return self._unit

    def set_unit(self, unit: Unit) -> None:
        if unit != self._unit:
            self._unit = unit
            self.unit_changed.emit(unit)

    def disconnect_service(self) -> None:
        self._off()
