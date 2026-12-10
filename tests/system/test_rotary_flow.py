"""Rotary (R3) end to end in the main window (offscreen) against FakeGrbl."""

from __future__ import annotations

import math
import re
from pathlib import Path

import pytest
from pytestqt.qtbot import QtBot

from kerf.app.workflows import y_steps_per_mm
from kerf.core.assets import AssetStore
from kerf.core.document import RotarySettings
from kerf.grbl.ports import PortInfo
from kerf.gui.job_wizard import JobWizard
from kerf.gui.main_window import MainWindow
from kerf.gui.rotary_dialog import RotaryDialog
from kerf.plan.rotary import initial_y_scale
from tests.support.appkit import FakeFarm, make_ctx, simple_doc
from tests.support.timebox import timebox  # noqa: F401  (autouse fixture)
from tests.system.test_gui_machine import PORT, _connect, _idle, _text_log

Y_WORD = re.compile(r"Y(-?\d+(?:\.\d+)?)")


def _window(
    qtbot: QtBot, tmp_path: Path, farm: FakeFarm | None = None, homing: bool = False
) -> tuple[MainWindow, FakeFarm]:
    farm = farm or FakeFarm()
    ctx = make_ctx(tmp_path, farm, [PortInfo(PORT, "CH340", 0x1A86, 0x7523)])
    if homing:  # a machine with homing switches may legitimately report $22=1
        m = ctx.config.get_machine("atomstack-a5")
        ctx.config.save_machine(m.model_copy(update={"has_homing": True}))
    win = MainWindow(ctx)
    qtbot.addWidget(win)
    win.show()
    win._load(simple_doc(50.0), AssetStore(), None)
    win.machine_panel.confirm_safety = lambda: True
    return win, farm


def _enable(win: MainWindow, object_d: float = 60.0) -> RotaryDialog:
    dlg = win.open_rotary_dialog()
    dlg.enabled_box.setChecked(True)
    dlg.object_spin.setValue(object_d)
    assert dlg.apply()
    return dlg


def _rot(win: MainWindow) -> RotarySettings:
    rot = win.service.document.rotary
    assert rot is not None
    return rot


def _y_max(lines: list[str]) -> float:
    ys = [float(m.group(1)) for x in lines if x[:1] in "GXYS" for m in Y_WORD.finditer(x)]
    assert ys, lines[:40]
    return max(ys)


def _burn_through_wizard(qtbot: QtBot, wiz: JobWizard) -> None:
    wiz.set_ack(True)
    for _ in range(3):
        wiz.go_next()
    qtbot.waitUntil(lambda: wiz.prepared is not None, timeout=10000)
    assert not wiz.blocking_issues(), [i.code for i in wiz.blocking_issues()]
    wiz.go_next()
    assert wiz.page() == "start"


def test_rotary_dialog_prefills_r3_and_shows_circumference(qtbot: QtBot, tmp_path: Path) -> None:
    win, _ = _window(qtbot, tmp_path)
    dlg = win.open_rotary_dialog()
    r3 = win.machine.rotaries[0]
    assert dlg.hardware_box.currentText() == r3.name
    assert dlg.steps_spin.value() == r3.steps_per_rev
    assert dlg.roller_spin.value() == r3.roller_diameter_mm
    dlg.object_spin.setValue(50.0)
    assert dlg.circ_label.text() == f"{math.pi * 50.0:.1f} mm"
    assert win.service.document.rotary is None  # nothing is written until Apply
    dlg.enabled_box.setChecked(True)
    assert dlg.apply()
    rot = _rot(win)
    assert rot.enabled
    assert not rot.calibrated
    assert rot.steps_per_rev == r3.steps_per_rev
    assert rot.y_scale == pytest.approx(
        initial_y_scale(r3.steps_per_rev, r3.roller_diameter_mm, y_steps_per_mm(win.machine))
    )
    assert "NOT calibrated" in dlg.scale_label.text()
    win.undo_stack.undo()
    assert win.service.document.rotary is None


def test_rotary_canvas_band_badge_and_rotate_label(qtbot: QtBot, tmp_path: Path) -> None:
    win, _ = _window(qtbot, tmp_path)
    assert win.scene.wrap_height_mm is None
    assert win.machine_panel.jog_pad.y_label == "Y"
    assert win.rotary_label.text() == ""
    _enable(win, 60.0)
    dlg = win.rotary_dialog
    assert dlg is not None
    assert win.scene.wrap_height_mm == pytest.approx(math.pi * 60.0)
    assert win.machine_panel.jog_pad.y_label == "rotate"
    assert win.machine_panel.jog_pad.buttons["up"].text() == "rotate+"
    assert "uncalibrated" in win.rotary_label.text()
    dlg.object_spin.setValue(40.0)
    dlg.apply()
    assert win.scene.wrap_height_mm == pytest.approx(math.pi * 40.0)
    win.new_project()  # a document without rotary clears all of it
    assert win.scene.wrap_height_mm is None
    assert win.machine_panel.jog_pad.y_label == "Y"
    assert win.rotary_label.text() == ""


def test_rotary_calibration_burn_requires_connection(qtbot: QtBot, tmp_path: Path) -> None:
    win, farm = _window(qtbot, tmp_path)
    dlg = _enable(win)
    assert dlg.open_burn_wizard() is None
    assert "Connect" in dlg.cal_result.text()
    assert not farm.fakes


def test_rotary_calibrate_stores_scale_and_scales_gcode(qtbot: QtBot, tmp_path: Path) -> None:
    win, farm = _window(qtbot, tmp_path)
    _connect(qtbot, win)
    dlg = _enable(win)
    qtbot.waitUntil(lambda: _idle(win.machine_panel), timeout=10000)
    rot0 = win.service.document.rotary
    assert rot0 is not None
    k0 = rot0.y_scale

    # 1. burn the test line through the job wizard; the G-code Y is scaled by y_scale
    wiz = dlg.open_burn_wizard()
    assert wiz is not None
    assert not wiz.jobs.controller.safety_ack  # nothing burns before the operator answers
    _burn_through_wizard(qtbot, wiz)
    codes = [wiz.issue_list.item(i).text() for i in range(wiz.issue_list.count())]
    assert any("ROTARY_UNCALIBRATED" in c for c in codes)
    assert not wiz.blocking_issues()
    wiz.start_button.click()
    qtbot.waitUntil(lambda: win.machine_panel.progress_bar.value() == 100, timeout=15000)
    assert _y_max(_text_log(farm)) == pytest.approx(100.0 * k0, abs=0.01)
    assert not _rot(win).calibrated  # the burn alone calibrates nothing

    # 2. a measurement outside the plausible range is rejected and stores nothing
    dlg.measured_spin.setValue(20.0)
    assert not dlg.store_calibration()
    assert not _rot(win).calibrated

    # 3. the measured length is stored: y_scale corrected, calibrated=True
    dlg.measured_spin.setValue(95.0)
    assert dlg.store_calibration()
    rot = win.service.document.rotary
    assert rot is not None
    assert rot.calibrated
    k1 = k0 * 100.0 / 95.0
    assert rot.y_scale == pytest.approx(k1)
    assert "NOT" not in dlg.scale_label.text()
    assert win.rotary_label.text() == "Rotary"

    # 4. a design job now emits Y scaled by the new factor, with no uncalibrated warning
    qtbot.waitUntil(lambda: _idle(win.machine_panel), timeout=10000)
    mark = len(farm.fakes[-1].log)
    win.open_start_wizard()
    wiz2 = win.wizard
    assert wiz2 is not None
    _burn_through_wizard(qtbot, wiz2)
    codes = [wiz2.issue_list.item(i).text() for i in range(wiz2.issue_list.count())]
    assert not any("ROTARY_UNCALIBRATED" in c for c in codes)
    wiz2.start_button.click()
    # the job starts and ends with M5 S0: wait for the footer, not the header
    qtbot.waitUntil(lambda: farm.fakes[-1].log[mark:].count("M5 S0") >= 2, timeout=15000)
    job = [x for x in farm.fakes[-1].log[mark:] if not x.startswith("RT:")]
    assert _y_max(job) == pytest.approx(60.0 * k1, abs=0.01)  # rect spans design Y 50..60


@pytest.mark.case("X-03")
def test_rotary_homing_enabled_is_blocked_in_the_wizard(qtbot: QtBot, tmp_path: Path) -> None:
    win, farm = _window(qtbot, tmp_path, FakeFarm(settings={22: "1"}), homing=True)
    win.machine_panel.connect_button.click()  # $22=1: GRBL starts locked in ALARM
    qtbot.waitUntil(lambda: win.machine_panel.home_button.isEnabled(), timeout=10000)
    _enable(win)
    win.open_start_wizard()
    wiz = win.wizard
    assert wiz is not None
    wiz.set_ack(True)
    for _ in range(3):
        wiz.go_next()
    qtbot.waitUntil(lambda: wiz.prepared is not None, timeout=10000)
    listed = [wiz.issue_list.item(i).text() for i in range(wiz.issue_list.count())]
    assert any("[BLOCK] ROTARY_HOMING_ENABLED" in t for t in listed)
    assert wiz.blocking_issues()
    assert not wiz.start_button.isEnabled()
    wiz.show_page("start")
    wiz.start()
    qtbot.wait(100)
    assert not any(x.startswith("G1") for x in _text_log(farm))


@pytest.mark.case("X-03")
def test_rotary_over_circumference_warns_in_the_wizard(qtbot: QtBot, tmp_path: Path) -> None:
    win, _ = _window(qtbot, tmp_path)
    _connect(qtbot, win)
    _enable(win, object_d=2.0)  # circumference 6.3 mm < the 10 mm design height
    win.open_start_wizard()
    wiz = win.wizard
    assert wiz is not None
    wiz.set_ack(True)
    for _ in range(3):
        wiz.go_next()
    qtbot.waitUntil(lambda: wiz.prepared is not None, timeout=10000)
    listed = [wiz.issue_list.item(i).text() for i in range(wiz.issue_list.count())]
    assert any("[WARN] OVER_CIRCUMFERENCE" in t for t in listed)
    assert not wiz.blocking_issues()  # a warning, not a block
