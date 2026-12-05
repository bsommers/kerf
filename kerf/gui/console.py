"""Console dock: the controller's traffic in a ring buffer (A15) and a line to send commands.

The widget keeps at most ``MAX_LINES`` lines; if ``log_path`` is given the full traffic is also
appended to that file (rotated once at ``LOG_ROTATE_BYTES``), so nothing is lost to the cap.
"""

from __future__ import annotations

import contextlib
import os
from collections.abc import Callable, Sequence
from pathlib import Path

from PySide6.QtWidgets import QLineEdit, QPlainTextEdit, QVBoxLayout, QWidget

from kerf.core.errors import KerfError
from kerf.grbl.controller import ConsoleLine

MAX_LINES = 5000
LOG_ROTATE_BYTES = 2_000_000
_PREFIX = {"tx": "> ", "rx": "< ", "warn": "! "}


class ConsoleWidget(QWidget):
    def __init__(
        self,
        send: Callable[[str], object] | None = None,
        log_path: Path | None = None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._send = send
        self._log_path = log_path
        self.view = QPlainTextEdit()
        self.view.setObjectName("console_view")
        self.view.setReadOnly(True)
        self.view.setMaximumBlockCount(MAX_LINES)
        self.input = QLineEdit()
        self.input.setObjectName("console_input")
        self.input.setPlaceholderText("Send a command (Enter)")
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.addWidget(self.view)
        lay.addWidget(self.input)
        self.input.returnPressed.connect(self._submit)

    def set_sender(self, send: Callable[[str], object] | None) -> None:
        self._send = send

    def line_count(self) -> int:
        return int(self.view.document().blockCount())

    def text(self) -> str:
        return str(self.view.toPlainText())

    def append_lines(self, lines: Sequence[ConsoleLine]) -> None:
        """Add a batch (one widget update per batch, not per line)."""
        if not lines:
            return
        text = "\n".join(_PREFIX.get(ln.direction, "") + ln.text for ln in lines)
        self.view.appendPlainText(text)
        self._log(text)

    def note(self, text: str) -> None:
        self.append_lines([ConsoleLine("warn", text)])

    def _submit(self) -> None:
        line = self.input.text().strip()
        if not line or self._send is None:
            return
        self.input.clear()
        try:
            self._send(line)
        except (KerfError, ValueError) as exc:
            self.note(str(exc))

    def _log(self, text: str) -> None:
        path = self._log_path
        if path is None:
            return
        with contextlib.suppress(OSError):
            path.parent.mkdir(parents=True, exist_ok=True)
            if path.exists() and path.stat().st_size > LOG_ROTATE_BYTES:
                os.replace(path, path.with_suffix(".log.1"))
            with path.open("a", encoding="utf-8") as fh:
                fh.write(text + "\n")
