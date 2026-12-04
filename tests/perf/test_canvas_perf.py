"""UI-06: canvas pan/zoom with 5k shapes, frame time p95 under 16 ms.

Measured by grabbing the viewport (``QWidget.grab``, a full synchronous paint) after each
pan/zoom step on the offscreen platform. That is the raster cost of one frame; it does not
include compositor or vsync time, which the offscreen platform does not have.
"""

from __future__ import annotations

import time
from pathlib import Path

import numpy as np
import pytest
from PySide6.QtCore import QPoint
from pytestqt.qtbot import QtBot

from kerf.core.document import EllipseShape, RectShape
from kerf.gui.main_window import MainWindow
from tests.support.appkit import make_ctx
from tests.support.projects import uid

N_SHAPES = 5000
FRAMES = 120
BUDGET_MS = 16.0


@pytest.mark.case("UI-06")
def test_pan_zoom_frame_time_with_5k_shapes(qtbot: QtBot, tmp_path: Path) -> None:
    win = MainWindow(make_ctx(tmp_path))
    qtbot.addWidget(win)
    win.resize(1280, 800)
    win.show()
    qtbot.waitExposed(win)
    shapes = []
    for i in range(N_SHAPES):
        x, y = (i % 100) * 3.9 + 2, (i // 100) * 8.0 + 5
        t = (1.0, 0.0, 0.0, 1.0, x, y)
        if i % 2:
            shapes.append(RectShape(id=uid(1000 + i), layer_id="L1", w=3, h=3, transform=t))
        else:
            shapes.append(
                EllipseShape(id=uid(1000 + i), layer_id="L1", rx=1.5, ry=1.5, transform=t)
            )
    win.service.add_shapes(shapes)
    view = win.canvas.view
    vp = view.viewport()
    view.fit_bed()
    for _ in range(5):  # warm up caches and the allocator
        vp.grab()

    times: list[float] = []
    centre = QPoint(vp.width() // 2, vp.height() // 2)
    for f in range(FRAMES):
        if f % 3 == 0:
            view.zoom_at(centre, 1.05 if (f // 30) % 2 == 0 else 1 / 1.05)
        else:
            view.pan_by(7 if f % 2 else -7, 4 if f % 2 else -4)
        t0 = time.perf_counter()
        pix = vp.grab()
        assert not pix.isNull()
        times.append((time.perf_counter() - t0) * 1000.0)
    p95 = float(np.percentile(times, 95))
    print(f"UI-06 frame ms: p50={np.percentile(times, 50):.2f} p95={p95:.2f} max={max(times):.2f}")
    assert p95 < BUDGET_MS
