"""Entry point: ``kerf-gui``."""

from __future__ import annotations

import sys
from collections.abc import Sequence
from pathlib import Path

from PySide6.QtWidgets import QApplication

from kerf.app.context import AppContext
from kerf.gui.main_window import MainWindow


def main(argv: Sequence[str] | None = None) -> int:
    args = list(sys.argv if argv is None else argv)
    app = QApplication.instance() or QApplication(args)
    ctx = AppContext.from_env()
    window = MainWindow(ctx)
    if not window.offer_recovery() and len(args) > 1:
        window.open_project(Path(args[1]))
    window.show()
    window.canvas.view.fit_bed()
    return app.exec()


if __name__ == "__main__":
    raise SystemExit(main())
