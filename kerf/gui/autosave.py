"""Autosave driver for the main window (D-07): a debounce timer on change, a periodic timer,
atomic writes through :class:`kerf.app.autosave.AutosaveStore`. A failed write never raises into
the UI; it is reported through ``on_error``."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path

from PySide6.QtCore import QObject, QTimer

from kerf.app.autosave import AutosaveStore
from kerf.app.services import DocumentService
from kerf.core.errors import KerfError
from kerf.gui.signals import GuiSignals

DEBOUNCE_MS = 2000


class AutosaveController(QObject):
    def __init__(
        self,
        store: AutosaveStore,
        service: DocumentService,
        signals: GuiSignals,
        source: Callable[[], Path | None],
        interval_s: int,
        on_error: Callable[[str], None],
        debounce_ms: int = DEBOUNCE_MS,
        parent: QObject | None = None,
    ) -> None:
        super().__init__(parent)
        self.store = store
        self.service = service
        self.source = source
        self.on_error = on_error
        self.dirty = False
        self.writes = 0
        self._debounce = QTimer(self)
        self._debounce.setSingleShot(True)
        self._debounce.setInterval(debounce_ms)
        self._debounce.timeout.connect(self.flush)
        self._periodic = QTimer(self)
        self._periodic.setInterval(max(1, interval_s) * 1000)
        self._periodic.timeout.connect(self.flush)
        self._periodic.start()
        signals.document_changed.connect(lambda _old, _new: self.touch())

    def touch(self) -> None:
        """The document changed: write after the debounce (restarts while edits keep coming)."""
        self.dirty = True
        self._debounce.start()

    def mark_clean(self) -> None:
        self.dirty = False
        self._debounce.stop()

    def flush(self) -> bool:
        """Write now if there is something unsaved."""
        if not self.dirty:
            return False
        self._debounce.stop()
        try:
            self.store.write(self.service.document, self.service.assets, self.source())
        except (KerfError, OSError) as exc:
            self.on_error(f"Autosave failed: {exc}")
            return False
        self.dirty = False
        self.writes += 1
        return True

    def discard(self, *sources: Path | None) -> None:
        self.mark_clean()
        for s in sources:
            self.store.discard(s)

    def stop(self) -> None:
        self._debounce.stop()
        self._periodic.stop()
