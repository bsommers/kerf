"""Virtual A5 simulator window and menu action (offscreen); no hardware, no serial port."""

from __future__ import annotations

from pathlib import Path

import pytest
from PySide6.QtGui import QAction, QColor, QImage
from pytestqt.qtbot import QtBot

from kerf.app.services import JobOptions
from kerf.app.simulator import VIRTUAL_URL
from kerf.core.assets import AssetStore
from kerf.core.errors import KerfError
from kerf.core.machine import MachineProfile
from kerf.grbl.controller import ControllerState
from kerf.grbl.fake import FakeGrbl
from kerf.grbl.ports import PortInfo
from kerf.grbl.transport import open_transport
from kerf.gui.main_window import MainWindow
from kerf.gui.simulator_window import SimulatorWindow
from tests.support.appkit import make_ctx, simple_doc
from tests.support.timebox import timebox  # noqa: F401  (autouse fixture)

READY = ControllerState.READY


def _red_pixels(img: QImage) -> int:
    n = 0
    for y in range(0, img.height(), 2):
        for x in range(0, img.width(), 2):
            c = QColor.fromRgba(img.pixel(x, y))
            if c.alpha() > 0 and c.red() > c.blue() + 40:
                n += 1
    return n


def _machine(tmp_path: Path) -> MachineProfile:
    return make_ctx(tmp_path).config.get_machine("atomstack-a5")


@pytest.mark.case("SIM-04")
def test_window_draws_burn_pixels_after_a_short_job_at_high_speed(
    qtbot: QtBot, tmp_path: Path
) -> None:
    win = SimulatorWindow(_machine(tmp_path))
    qtbot.addWidget(win)
    fake = FakeGrbl({22: "0"}, time_scale=1.0)
    fake.open()
    win.speed_box.setCurrentIndex(win.speed_box.findData(100))
    win.attach(fake)
    assert fake.time_scale == pytest.approx(0.01)
    for line in ("M4 S800", "G1 X40 Y30 F6000", "G1 X0 Y30", "M5"):
        fake.write(line.encode() + b"\n")
    qtbot.waitUntil(lambda: _red_pixels(win.view.layer) > 20, timeout=5000)
    qtbot.waitUntil(lambda: win.state_label.text() == "Idle", timeout=5000)
    qtbot.waitUntil(lambda: "X 0.0  Y 30.0" in win.pos_label.text(), timeout=5000)
    assert win.power_label.text() == "Power 0%"
    assert not win.grab().isNull()
    win.clear_button.click()
    assert _red_pixels(win.view.layer) == 0
    win.detach()
    assert win.state_label.text() == "Not attached"


@pytest.mark.case("SIM-04")
def test_speed_selector_sets_the_fakes_time_scale(qtbot: QtBot, tmp_path: Path) -> None:
    win = SimulatorWindow(_machine(tmp_path))
    qtbot.addWidget(win)
    fake = FakeGrbl({22: "0"}, time_scale=1.0)
    fake.open()
    win.attach(fake)
    labels = [win.speed_box.itemText(i) for i in range(win.speed_box.count())]
    assert labels == ["1x", "2x", "5x", "10x", "25x", "50x", "100x"]
    for n in (2, 5, 10, 25, 50, 100, 1):
        win.speed_box.setCurrentIndex(win.speed_box.findData(n))
        assert fake.time_scale == pytest.approx(1.0 / n)


@pytest.mark.case("SIM-04")
def test_window_shows_bed_and_honeycomb_working_area(qtbot: QtBot, tmp_path: Path) -> None:
    m = _machine(tmp_path)
    win = SimulatorWindow(m)
    qtbot.addWidget(win)
    assert (win.view.bed_w, win.view.bed_h) == (m.bed_w_mm, m.bed_h_mm)
    area = win.view.area
    assert area is not None
    assert (area.width, area.height) == (380.0, 284.0)


def _sim_window(qtbot: QtBot, tmp_path: Path) -> MainWindow:
    ctx = make_ctx(tmp_path, open_transport, [PortInfo("/dev/ttyUSB0", "CH340", 0x1A86, 0x7523)])
    win = MainWindow(ctx)
    qtbot.addWidget(win)
    win.show()
    win._load(simple_doc(50.0), AssetStore(), None)
    win.machine_panel.confirm_safety = lambda: True
    return win


@pytest.mark.case("SIM-05")
def test_menu_action_connects_virtual_a5_opens_window_and_disconnect_detaches(
    qtbot: QtBot, tmp_path: Path
) -> None:
    win = _sim_window(qtbot, tmp_path)
    panel = win.machine_panel
    action = win.findChild(QAction, "action_machine.virtual")
    assert action is not None
    assert action.text() == "Connect Virtual A5 (simulator)"
    assert VIRTUAL_URL.startswith("fake://")
    action.trigger()
    qtbot.waitUntil(lambda: panel.controller is not None and panel.controller.state is READY)
    qtbot.waitUntil(lambda: win.simulator_window is not None and win.simulator_window.attached)
    sim = win.simulator_window
    assert sim is not None
    assert sim.isVisible()
    assert panel.session is not None
    assert isinstance(panel.session.transport, FakeGrbl)
    panel.disconnect_machine()
    qtbot.waitUntil(lambda: panel.session is None, timeout=10000)
    assert not sim.attached
    assert sim.state_label.text() == "Not attached"


@pytest.mark.case("SIM-06")
def test_full_job_through_job_service_at_speed_burns_and_ends_ready(
    qtbot: QtBot, tmp_path: Path
) -> None:
    win = _sim_window(qtbot, tmp_path)
    panel = win.machine_panel
    win.connect_virtual()
    qtbot.waitUntil(lambda: win.simulator_window is not None and win.simulator_window.attached)
    sim = win.simulator_window
    assert sim is not None
    sim.speed_box.setCurrentIndex(sim.speed_box.findData(100))
    qtbot.waitUntil(lambda: panel.controller is not None and panel.controller.state is READY)
    jobs = panel.jobs
    assert jobs is not None
    doc, assets = win.service.document, win.service.assets
    # Same gates as real hardware: without the safety acknowledgement nothing starts.
    jobs.controller.set_safety_ack(False)
    with pytest.raises(KerfError):
        jobs.start(doc, assets, JobOptions(), confirm_safety=False)
    running = jobs.start(doc, assets, JobOptions(), confirm_safety=True)
    qtbot.waitUntil(lambda: running.handle.wait(0.0), timeout=20000)
    assert running.handle.ok is True
    assert panel.controller is not None
    qtbot.waitUntil(lambda: panel.controller is not None and panel.controller.state is READY)
    qtbot.waitUntil(lambda: _red_pixels(sim.view.layer) > 20, timeout=5000)
    win.close()
    assert not sim.attached
