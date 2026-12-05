"""Camera dock and wizard in the main window (offscreen); a fake source, never a device."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path

import numpy as np
from pytestqt.qtbot import QtBot

from kerf.app.context import AppContext
from kerf.core.camera import BedAlignment, CameraCalibration
from kerf.core.geometry import Pt
from kerf.gui.camera_wizard import CameraWizard
from kerf.gui.main_window import MainWindow
from kerf.vision.source import CameraSource, FileCamera
from tests.support.appkit import make_ctx
from tests.support.fakecam import FIXTURES, board_frames

TRUTH = json.loads((FIXTURES / "truth.json").read_text())


def _ctx(tmp_path: Path, files: list[Path]) -> AppContext:
    ctx = make_ctx(tmp_path)

    def factory(_key: str) -> CameraSource:
        return FileCamera(files, loop=True)

    ctx.open_camera = factory
    return ctx


def _window(qtbot: QtBot, ctx: AppContext) -> MainWindow:
    win = MainWindow(ctx)
    qtbot.addWidget(win)
    win.show()
    return win


def test_dock_opacity_and_overlay_survives_reload(qtbot: QtBot, tmp_path: Path) -> None:
    ctx = _ctx(tmp_path, [FIXTURES / "targets.png"])
    win = _window(qtbot, ctx)
    dock = win.camera_dock
    assert win.docks["camera"].widget() is dock
    assert not dock.item.isVisible()  # no alignment yet: nothing is drawn
    assert "not aligned" in dock.setup_label.text()

    h = np.linalg.inv(np.array(TRUTH["h_bed_to_px"]))
    al = BedAlignment(
        setup_profile="flat", H=h.tolist(), residual_mm=0.3, created_at=datetime.now(UTC)
    )
    cal = dock.service.calibration().model_copy(update={"alignments": {"flat": al}})
    dock.service._save(cal)
    dock.refresh_calibration()
    assert "aligned, residual 0.30" in dock.setup_label.text()

    dock.opacity.setValue(30)
    assert abs(dock.item.opacity() - 0.3) < 1e-9
    assert abs(dock.service.overlay.opacity - 0.3) < 1e-9

    dock.start_button.click()
    qtbot.waitUntil(lambda: dock.item.isVisible(), timeout=5000)
    assert dock.item.pixmap().width() == 800
    assert dock.item.pixmap().height() == 820
    assert dock.item.zValue() < 0
    assert win.scene.background_item is dock.item

    win.new_project()  # scene.load() clears every item; the overlay must survive
    assert dock.item.scene() is win.scene

    dock.take_snapshot()
    assert dock.mode_box.currentIndex() == 1
    assert dock.service.overlay.mode == "snapshot"
    dock.start_button.click()  # stop
    assert not dock.service.running


def test_wizard_lens_and_alignment_flow(qtbot: QtBot, tmp_path: Path) -> None:
    ctx = _ctx(tmp_path, sorted(FIXTURES.glob("board_*.png")))
    win = _window(qtbot, ctx)
    dock = win.camera_dock
    wiz = CameraWizard(dock.service, lambda: None)
    qtbot.addWidget(wiz)
    assert not wiz.capture_lens_view()  # camera not running
    assert not wiz.burn_targets()  # no machine session
    dock.service.start()
    qtbot.waitUntil(lambda: dock.service.latest_frame() is not None, timeout=5000)
    assert wiz.capture_lens_view()
    assert not wiz.lens_run.isEnabled()
    wiz.lens_views = board_frames()
    assert wiz.run_calibration()
    assert dock.service.calibration().lens is not None
    dock.service.stop()

    # alignment from the burned-target picture: detection, then the click fallback
    dock.service._factory = lambda _k: FileCamera([FIXTURES / "targets.png"], loop=True)
    wiz.service.save_lens(dock.service.calibration().lens)  # type: ignore[arg-type]
    dock.service.start()

    def _targets_frame() -> bool:  # the last chessboard frame stays cached until replaced
        f = dock.service.latest_frame()
        return f is not None and f.shape[:2] == (480, 640)

    qtbot.waitUntil(_targets_frame, timeout=5000)
    dock.service.stop()
    frame = dock.service.latest_frame()
    assert frame is not None
    # The stored lens is for the 480x360 chessboard camera, the targets view is 640x480.
    assert wiz.capture_alignment()
    assert not wiz.solve()
    assert "recalibrate" in wiz.align_result.text()

    wiz.service._save(CameraCalibration(camera_key=wiz.service.camera_key))  # no lens
    wiz.detected = []
    for p in TRUTH["target_px"]:
        wiz.add_click(Pt(p[0], p[1]))
    assert wiz.solve_button.isEnabled()
    assert wiz.solve()
    assert "Saved alignment for 'flat'" in wiz.align_result.text()
    assert dock.service.alignment() is not None
