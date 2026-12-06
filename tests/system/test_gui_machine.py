"""Machine dock, console, bridge, preview and start-job wizard in the main window (offscreen).

Every machine is a FakeGrbl handed out by ``FakeFarm``; nothing touches a serial port.
"""

# ruff: noqa: PT018

from __future__ import annotations

import threading
from pathlib import Path

import pytest
from PySide6.QtCore import QCoreApplication
from pytestqt.qtbot import QtBot

from kerf.core.assets import AssetStore
from kerf.core.geometry import Pt, Rect
from kerf.core.units import Unit
from kerf.grbl.controller import (
    ConsoleLine,
    Controller,
    ControllerState,
    LineAcked,
    StatusUpdated,
)
from kerf.grbl.ports import PortInfo
from kerf.grbl.protocol import MachineState, StatusReport
from kerf.gui.console import MAX_LINES, ConsoleWidget
from kerf.gui.controller_bridge import ControllerBridge
from kerf.gui.job_wizard import JobWizard
from kerf.gui.jog_pad import JogPad
from kerf.gui.machine_panel import MachinePanel
from kerf.gui.main_window import MainWindow
from kerf.gui.preview_window import SLIDER_STEPS, PlaybackClock, PreviewWindow
from tests.support.appkit import FakeFarm, make_ctx, simple_doc
from tests.support.timebox import timebox  # noqa: F401  (autouse fixture)

PORT = "/dev/ttyUSB0"
READY = ControllerState.READY
SLOW = 10.0  # FakeGrbl time_scale: a few seconds for the demo job


def _window(
    qtbot: QtBot,
    tmp_path: Path,
    *,
    farm: FakeFarm | None = None,
    homing: bool = False,
    ports: list[PortInfo] | None = None,
    x: float = 50.0,
) -> tuple[MainWindow, FakeFarm]:
    farm = farm or FakeFarm()
    ctx = make_ctx(tmp_path, farm, ports or [PortInfo(PORT, "CH340", 0x1A86, 0x7523)])
    if homing:
        m = ctx.config.get_machine("atomstack-a5")
        ctx.config.save_machine(m.model_copy(update={"has_homing": True}))
    win = MainWindow(ctx)
    qtbot.addWidget(win)
    win.show()
    win._load(simple_doc(x), AssetStore(), None)
    win.machine_panel.confirm_safety = lambda: True
    return win, farm


def _connect(qtbot: QtBot, win: MainWindow) -> None:
    panel = win.machine_panel
    panel.connect_button.click()
    qtbot.waitUntil(
        lambda: panel.controller is not None and panel.controller.state is READY, timeout=10000
    )


def _idle(panel: MachinePanel) -> bool:
    st = panel.controller.last_status if panel.controller else None
    return st is not None and st.state is MachineState.IDLE


def _text_log(farm: FakeFarm) -> list[str]:
    return [x for x in farm.fakes[-1].log if not x.startswith("RT:")]


def _run_wizard_to_start(qtbot: QtBot, win: MainWindow) -> JobWizard:
    win.open_start_wizard()
    wiz = win.wizard
    assert wiz is not None
    wiz.set_ack(True)
    wiz.go_next()  # focus
    wiz.go_next()  # air
    wiz.go_next()  # preflight
    qtbot.waitUntil(lambda: wiz.prepared is not None, timeout=10000)
    wiz.go_next()  # frame / start
    assert wiz.page() == "start"
    return wiz


# ------------------------------------------------------------------------------- UI-03


@pytest.mark.case("UI-03")
def test_connect_jog_run_progress_stop_laser_off_last(qtbot: QtBot, tmp_path: Path) -> None:
    win, farm = _window(qtbot, tmp_path, farm=FakeFarm(time_scale=SLOW))
    panel = win.machine_panel
    assert not panel.jog_pad.isEnabled()  # nothing works before connecting
    _connect(qtbot, win)
    assert panel.jog_pad.isEnabled()
    assert farm.calls == [(PORT, 115200)]
    assert win.ctx.prefs().last_port == PORT

    panel.jog_pad.buttons["right"].click()  # default step 1 mm
    qtbot.waitUntil(lambda: any(x.startswith("$J=G91 G21 X1 Y0") for x in _text_log(farm)))
    panel.jog_pad.buttons["up"].click()
    qtbot.waitUntil(lambda: any(x.startswith("$J=G91 G21 X0 Y1") for x in _text_log(farm)))
    qtbot.waitUntil(lambda: panel.dro_x.text() == "1.00 mm", timeout=10000)
    qtbot.waitUntil(lambda: _idle(panel), timeout=10000)  # preflight wants an Idle machine

    wiz = _run_wizard_to_start(qtbot, win)
    wiz.start_button.click()
    qtbot.waitUntil(lambda: panel.controller.state is ControllerState.RUNNING, timeout=10000)
    qtbot.waitUntil(lambda: panel.progress_bar.value() > 0, timeout=10000)
    assert "ETA" in panel.eta_label.text()

    panel.stop_button.click()
    qtbot.waitUntil(lambda: panel.controller.state is READY, timeout=15000)
    assert any(x.startswith("RT:") for x in farm.fakes[-1].log)  # hold / reset went out
    assert panel.progress_bar.value() < 100

    panel.connect_button.click()  # Disconnect
    qtbot.waitUntil(lambda: panel.session is None, timeout=15000)
    sent = _text_log(farm)
    assert sent[-1] == "M5 S0"
    assert not any(x.startswith("G1") for x in sent[sent.index("M5 S0", len(sent) - 3) :])


@pytest.mark.case("UI-03")
def test_ports_ranked_with_usb_bridges_first(qtbot: QtBot, tmp_path: Path) -> None:
    ports = [
        PortInfo("/dev/ttyS0", "", None, None),
        PortInfo("/dev/ttyACM0", "Other", 0x2341, 0x0043),
        PortInfo("/dev/ttyUSB1", "CP2102", 0x10C4, 0xEA60),
        PortInfo("/dev/ttyUSB0", "CH340", 0x1A86, 0x7523),
    ]
    win, _ = _window(qtbot, tmp_path, ports=ports)
    box = win.machine_panel.port_box
    assert [box.itemData(i) for i in range(box.count())][:2] == ["/dev/ttyUSB0", "/dev/ttyUSB1"]
    assert "bridge" in box.itemText(0)
    assert win.machine_panel.selected_port() == "/dev/ttyUSB0"


@pytest.mark.case("UI-03")
def test_home_disabled_without_homing_switches(qtbot: QtBot, tmp_path: Path) -> None:
    win, _ = _window(qtbot, tmp_path)
    _connect(qtbot, win)
    assert not win.machine_panel.home_button.isEnabled()
    assert win.machine_panel.unlock_button.isEnabled()

    win2, _ = _window(qtbot, tmp_path / "h", farm=FakeFarm({22: "1"}), homing=True)
    assert win2.machine.has_homing
    win2.machine_panel.connect_button.click()  # $22=1: GRBL starts locked in ALARM
    qtbot.waitUntil(lambda: win2.machine_panel.home_button.isEnabled(), timeout=10000)
    assert win2.machine_panel.controller.state is ControllerState.ALARM


@pytest.mark.case("UI-03")
def test_origin_and_goto_use_display_unit(qtbot: QtBot, tmp_path: Path) -> None:
    win, farm = _window(qtbot, tmp_path)
    panel = win.machine_panel
    _connect(qtbot, win)
    panel.origin_button.click()
    qtbot.waitUntil(lambda: "G10 L20 P1 X0 Y0" in _text_log(farm))
    win.set_display_unit(Unit.IN)
    assert "in" in panel.goto_x_label.text()
    panel.goto_x.setText("1")  # one inch
    panel.goto_y.setText("0.5")
    panel.goto_button.click()
    qtbot.waitUntil(lambda: any(x.startswith("$J=G90 G21 X25.4 Y12.7") for x in _text_log(farm)))
    qtbot.waitUntil(lambda: panel.dro_x.text() == "1.000 in", timeout=10000)
    assert panel.jog_pad.step_box.itemText(1).endswith(" in")
    panel.goto_x.setText("not a length")
    panel.goto_button.click()
    assert "Go to" in panel.message_label.text()


@pytest.mark.case("UI-03")
def test_hold_to_fire_is_clamped_and_off_on_release(qtbot: QtBot, tmp_path: Path) -> None:
    win, farm = _window(qtbot, tmp_path)
    panel = win.machine_panel
    _connect(qtbot, win)
    panel.begin_fire(50.0)  # far above fire_max_pct (1 %): the controller clamps to S10
    qtbot.waitUntil(lambda: "M3 S10" in _text_log(farm))
    assert not any(x.startswith("M3 S") and x != "M3 S10" for x in _text_log(farm))
    panel.end_fire()
    qtbot.waitUntil(lambda: _text_log(farm)[-1] == "M5 S0")

    n = _text_log(farm).count("M3 S10")
    panel.fire_button.pressed.emit()
    qtbot.waitUntil(lambda: _text_log(farm).count("M3 S10") == n + 1)
    panel.fire_button.released.emit()
    qtbot.waitUntil(lambda: _text_log(farm)[-1] == "M5 S0")


@pytest.mark.case("UI-03")
def test_fire_needs_the_safety_acknowledgement(qtbot: QtBot, tmp_path: Path) -> None:
    win, farm = _window(qtbot, tmp_path)
    panel = win.machine_panel
    _connect(qtbot, win)
    panel.confirm_safety = lambda: False
    panel.begin_fire()
    qtbot.wait(100)
    assert not any(x.startswith("M3") for x in _text_log(farm))
    assert not panel.controller.safety_ack


@pytest.mark.case("UI-07")
def test_stop_and_esc_reach_controller_stop(
    qtbot: QtBot, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    win, _ = _window(qtbot, tmp_path, farm=FakeFarm(time_scale=SLOW))
    panel = win.machine_panel
    _connect(qtbot, win)
    calls: list[str] = []
    real = Controller.stop

    def spy(self: Controller) -> None:
        calls.append("stop")
        real(self)

    monkeypatch.setattr(Controller, "stop", spy)
    assert not win.esc_shortcut.isEnabled()  # Esc is left to the tools while idle
    panel.stop_button.click()
    assert calls == ["stop"]

    wiz = _run_wizard_to_start(qtbot, win)
    wiz.start_button.click()
    qtbot.waitUntil(lambda: panel.controller.state is ControllerState.RUNNING, timeout=10000)
    qtbot.waitUntil(win.esc_shortcut.isEnabled)
    win.esc_shortcut.activated.emit()
    assert calls == ["stop", "stop"]
    qtbot.waitUntil(lambda: panel.controller.state is READY, timeout=15000)


@pytest.mark.case("UI-03")
def test_pause_and_resume(qtbot: QtBot, tmp_path: Path) -> None:
    win, _ = _window(qtbot, tmp_path, farm=FakeFarm(time_scale=SLOW))
    panel = win.machine_panel
    _connect(qtbot, win)
    wiz = _run_wizard_to_start(qtbot, win)
    wiz.start_button.click()
    qtbot.waitUntil(lambda: panel.controller.state is ControllerState.RUNNING, timeout=10000)
    qtbot.waitUntil(panel.pause_button.isEnabled)  # the dock follows the controller at 20 Hz
    panel.pause_button.click()
    qtbot.waitUntil(lambda: panel.controller.state is ControllerState.PAUSED, timeout=10000)
    qtbot.waitUntil(lambda: panel.pause_button.text() == "Resume")
    panel.pause_button.click()
    qtbot.waitUntil(lambda: panel.controller.state is ControllerState.RUNNING, timeout=10000)
    panel.stop_button.click()
    qtbot.waitUntil(lambda: panel.controller.state is READY, timeout=15000)


@pytest.mark.case("UI-03")
def test_camera_wizard_gets_the_job_service(qtbot: QtBot, tmp_path: Path) -> None:
    win, _ = _window(qtbot, tmp_path)
    assert win.camera_dock.job_service() is None
    _connect(qtbot, win)
    assert win.camera_dock.job_service() is win.machine_panel.jobs
    assert win.machine_panel.jobs is not None


@pytest.mark.case("UI-03")
def test_frame_goes_through_job_service(qtbot: QtBot, tmp_path: Path) -> None:
    win, farm = _window(qtbot, tmp_path)
    panel = win.machine_panel
    _connect(qtbot, win)
    panel.frame_button.click()
    qtbot.waitUntil(lambda: any(x.startswith("G0 X50 Y50") for x in _text_log(farm)), timeout=10000)
    assert panel.controller.safety_ack


def test_gui_never_calls_run_job_directly() -> None:
    root = Path(__file__).resolve().parents[2] / "kerf" / "gui"
    offenders = [p.name for p in root.glob("*.py") if ".run_job(" in p.read_text()]
    assert offenders == []


@pytest.mark.case("UI-03")
def test_jog_pad_keys_and_rotary_label(qtbot: QtBot) -> None:
    pad = JogPad([0.1, 1, 10], Unit.MM)
    qtbot.addWidget(pad)
    got: list[tuple[float, float]] = []
    pad.jog.connect(lambda dx, dy: got.append((dx, dy)))
    assert pad.buttons["up"].text() == "Y+"
    pad.set_y_label("rotate")
    assert pad.buttons["up"].text() == "rotate+"
    assert pad.y_label == "rotate"
    from PySide6.QtCore import Qt
    from PySide6.QtTest import QTest

    pad.show()
    QTest.keyClick(pad, Qt.Key.Key_Up)
    QTest.keyClick(pad, Qt.Key.Key_Right, Qt.KeyboardModifier.ShiftModifier)
    QTest.keyClick(pad, Qt.Key.Key_Left, Qt.KeyboardModifier.AltModifier)
    assert got == [(0.0, 1.0), (10.0, 0.0), (-0.1, 0.0)]


# ------------------------------------------------------------------------------- bridge, console


def test_bridge_delivers_on_gui_thread_and_coalesces(qtbot: QtBot) -> None:
    bridge = ControllerBridge(min_interval_s=0.02)
    main = threading.current_thread()
    seen_threads: set[threading.Thread] = set()
    statuses: list[object] = []
    acks: list[int] = []
    console: list[ConsoleLine] = []

    def on_status(r: object) -> None:
        seen_threads.add(threading.current_thread())
        statuses.append(r)

    bridge.status.connect(on_status)
    bridge.progress.connect(acks.append)
    bridge.console_lines.connect(console.extend)
    report = StatusReport(MachineState.IDLE, wpos=Pt(1, 2))

    def producer() -> None:
        for i in range(2000):
            bridge.post(StatusUpdated(report))
            bridge.post(LineAcked(i))
            bridge.post(ConsoleLine("rx", "ok"))

    th = threading.Thread(target=producer)
    th.start()
    th.join()
    qtbot.waitUntil(lambda: len(console) == 2000, timeout=5000)
    qtbot.waitUntil(lambda: acks and acks[-1] == 1999, timeout=5000)
    assert seen_threads <= {main}
    assert 0 < len(statuses) < 2000  # coalesced
    assert acks == sorted(acks)  # never out of order


@pytest.mark.case("UI-03")
def test_console_ring_buffer_and_full_log(qtbot: QtBot, tmp_path: Path) -> None:
    log = tmp_path / "console.log"
    con = ConsoleWidget(log_path=log)
    qtbot.addWidget(con)
    for start in range(0, 12000, 1000):
        con.append_lines([ConsoleLine("rx", f"line {i}") for i in range(start, start + 1000)])
    assert con.line_count() <= MAX_LINES
    assert "line 11999" in con.text()
    assert "line 0\n" not in con.text() + "\n"
    assert len(log.read_text().splitlines()) == 12000  # the file keeps everything
    sent: list[str] = []
    con.set_sender(sent.append)
    con.input.setText("$$")
    con.input.returnPressed.emit()
    assert sent == ["$$"]


@pytest.mark.case("UI-03")
def test_console_shows_traffic_from_the_machine(qtbot: QtBot, tmp_path: Path) -> None:
    win, _ = _window(qtbot, tmp_path)
    _connect(qtbot, win)
    qtbot.waitUntil(lambda: "Grbl" in win.console.text(), timeout=5000)
    win.console.input.setText("G0 X1")  # needs the ack: the controller blocks it
    win.console.input.returnPressed.emit()
    assert "safety acknowledgement" in win.console.text()


# ------------------------------------------------------------------------------- preview


@pytest.mark.case("UI-03")
def test_preview_scrubber_follows_time(qtbot: QtBot) -> None:
    prev = PreviewWindow(Rect(0, 0, 100, 100))
    qtbot.addWidget(prev)
    prev.show()
    lines = ["G21", "G90", "G0 X10 Y10", "M4 S500", "G1 X60 Y10 F3000", "G1 X60 Y60", "M5 S0"]
    prev.load_lines(lines)
    qtbot.waitUntil(lambda: prev.model.count > 0, timeout=5000)
    assert prev.model.count == 2
    assert prev.canvas.upto == prev.model.count  # whole job at first
    total = prev.model.total_s
    assert total == pytest.approx((50 / 3000 + 50 / 3000) * 60, rel=0.02)
    prev.slider.setValue(0)
    assert prev.canvas.upto == 0
    prev.slider.setValue(500)
    assert 0 < prev.canvas.upto < prev.model.count
    assert "s of" in prev.time_label.text()
    assert not prev.canvas.grab().isNull()


# ------------------------------------------------------------------------------- UI-05


@pytest.mark.case("UI-05")
def test_wizard_blocks_start_until_ack_and_clean_preflight(qtbot: QtBot, tmp_path: Path) -> None:
    win, farm = _window(qtbot, tmp_path)
    _connect(qtbot, win)
    win.open_start_wizard()
    wiz = win.wizard
    assert wiz is not None
    assert wiz.page() == "safety"
    assert not wiz.next_button.isEnabled()  # no ack yet
    assert not wiz.start_button.isEnabled()

    # Even if the last page is reached some other way, Start needs the acknowledgement.
    wiz.show_page("start")
    assert not wiz.start_button.isEnabled()
    wiz.start()
    qtbot.wait(100)
    assert "G1" not in " ".join(_text_log(farm))
    assert not wiz.jobs.controller.safety_ack

    wiz.show_page("safety")
    for i, box in enumerate(wiz.ack_boxes.values()):
        box.setChecked(True)
        assert wiz.next_button.isEnabled() == (i == len(wiz.ack_boxes) - 1)
    assert wiz.jobs.controller.safety_ack
    wiz.go_next()
    assert "22 mm" in wiz.focus_label.text() and "gauge" in wiz.focus_label.text()
    wiz.go_next()
    assert "pump" in wiz.air_label.text()
    wiz.go_next()
    qtbot.waitUntil(lambda: wiz.prepared is not None, timeout=10000)
    codes = [wiz.issue_list.item(i).text() for i in range(wiz.issue_list.count())]
    assert not wiz.blocking_issues()
    assert any("[WARN] BOUNDS_UNVERIFIED" in c for c in codes)  # warnings are listed too
    assert wiz.next_button.isEnabled()
    wiz.go_next()
    assert wiz.start_button.isEnabled()

    # A clean preflight alone is not enough: with the signals muted (so the stale-preflight reset
    # cannot help) a missing acknowledgement must still keep Start closed.
    box = wiz.ack_boxes["present"]
    box.blockSignals(True)
    box.setChecked(False)
    box.blockSignals(False)
    assert wiz.prepared is not None
    assert not wiz.blocking_issues()
    wiz._update_buttons()
    assert not wiz.can_start()
    assert not wiz.start_button.isEnabled()
    box.setChecked(True)
    wiz.recheck()
    qtbot.waitUntil(lambda: wiz.prepared is not None, timeout=10000)
    assert wiz.start_button.isEnabled()

    wiz.ack_boxes["fire"].setChecked(False)  # withdrawing any acknowledgement closes Start again
    assert not wiz.start_button.isEnabled()
    assert not wiz.jobs.controller.safety_ack


@pytest.mark.case("UI-05")
def test_wizard_lists_every_blocking_issue_and_disables_start(qtbot: QtBot, tmp_path: Path) -> None:
    win, farm = _window(qtbot, tmp_path, x=500.0)  # the rectangle sits beyond the 400 mm bed
    _connect(qtbot, win)
    win.open_start_wizard()
    wiz = win.wizard
    assert wiz is not None
    wiz.set_ack(True)
    for _ in range(3):
        wiz.go_next()
    assert wiz.page() == "preflight"
    qtbot.waitUntil(lambda: wiz.prepared is not None, timeout=10000)
    expected = {i.code: i.severity for i in wiz.prepared.issues}
    assert expected.get("OUT_OF_BED") == "block"
    listed = [wiz.issue_list.item(i).text() for i in range(wiz.issue_list.count())]
    assert len(listed) == len(wiz.prepared.issues) >= 2
    for code, sev in expected.items():
        assert any(f"[{sev.upper()}] {code}:" in t for t in listed)
    assert wiz.blocking_issues()
    assert "blocking" in wiz.preflight_summary.text()
    assert not wiz.next_button.isEnabled()
    assert not wiz.start_button.isEnabled()
    wiz.show_page("start")
    assert not wiz.start_button.isEnabled()
    wiz.start()
    qtbot.wait(100)
    assert not any(x.startswith("G1") for x in _text_log(farm))

    # Fixing the document and checking again clears the block.
    win._load(simple_doc(50.0), AssetStore(), None)
    wiz.show_page("preflight")
    qtbot.waitUntil(lambda: wiz.prepared is not None, timeout=10000)
    assert not wiz.blocking_issues()
    wiz.show_page("start")
    assert wiz.start_button.isEnabled()


@pytest.mark.case("UI-05")
def test_wizard_start_goes_through_job_service_and_tracks_progress(
    qtbot: QtBot, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from kerf.app import services

    win, farm = _window(qtbot, tmp_path)
    _connect(qtbot, win)
    calls: list[bool] = []
    real = services.JobService.start

    def spy(self: services.JobService, *a: object, **kw: bool) -> services.RunningJob:
        calls.append(kw["confirm_safety"])
        return real(self, *a, **kw)  # type: ignore[arg-type]

    monkeypatch.setattr(services.JobService, "start", spy)
    wiz = _run_wizard_to_start(qtbot, win)
    wiz.start_button.click()
    qtbot.waitUntil(lambda: calls == [True], timeout=10000)
    qtbot.waitUntil(lambda: win.machine_panel.progress_bar.value() == 100, timeout=15000)
    sent = _text_log(farm)
    assert "M5 S0" in sent and any(x.startswith("G1") for x in sent)
    assert not wiz.isVisible()
    QCoreApplication.processEvents()


@pytest.mark.case("UI-05")
def test_cancelling_the_wizard_withdraws_the_acknowledgement(qtbot: QtBot, tmp_path: Path) -> None:
    win, _ = _window(qtbot, tmp_path)
    _connect(qtbot, win)
    win.open_start_wizard()
    wiz = win.wizard
    assert wiz is not None
    wiz.set_ack(True)
    assert win.machine_panel.controller.safety_ack
    wiz.cancel_button.click()
    assert not win.machine_panel.controller.safety_ack


def test_run_without_connection_does_not_open_a_wizard(
    qtbot: QtBot, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from PySide6.QtWidgets import QMessageBox

    shown: list[str] = []
    monkeypatch.setattr(QMessageBox, "information", lambda *a: shown.append(str(a[2])))
    win, _ = _window(qtbot, tmp_path)
    win.open_start_wizard()
    assert win.wizard is None
    assert shown and "Connect" in shown[0]


# ------------------------------------------------------------------------------- UI-12


def _loaded_preview(qtbot: QtBot) -> PreviewWindow:
    prev = PreviewWindow(Rect(0, 0, 100, 100))
    qtbot.addWidget(prev)
    prev.show()
    lines = ["G21", "G90", "G0 X10 Y10", "M4 S500", "G1 X60 Y10 F3000", "G1 X60 Y60", "M5 S0"]
    prev.load_lines(lines)
    qtbot.waitUntil(lambda: prev.model.count > 0, timeout=5000)
    return prev  # total 2 s of burn plus the rapid


@pytest.mark.case("UI-12")
def test_playback_clock_advances_by_speed_and_stops_at_the_end() -> None:
    clock = PlaybackClock()
    clock.start(total_s=10.0, at_s=10.0)  # at the end: Play restarts from 0
    assert clock.t_s == 0.0 and clock.playing
    assert clock.advance(1.0, speed=2) == pytest.approx(2.0)
    assert clock.advance(10.0, speed=1) == pytest.approx(10.0)
    assert not clock.playing  # stops at the end
    clock.start(total_s=10.0, at_s=4.0)
    assert clock.t_s == 4.0
    clock.pause()
    assert clock.advance(1.0, speed=100) == 4.0  # paused: time does not move


@pytest.mark.case("UI-12")
def test_play_button_animates_the_preview_and_returns_to_play(qtbot: QtBot) -> None:
    prev = _loaded_preview(qtbot)
    assert prev.play_button.text() == "Play"
    assert [prev.speed_box.itemData(i) for i in range(prev.speed_box.count())] == [
        1,
        2,
        5,
        10,
        25,
        50,
        100,
    ]
    prev.speed_box.setCurrentIndex(prev.speed_box.findData(100))
    prev.play_button.click()  # starts from 0 because the scrubber is at the end
    assert prev.play_button.text() == "Pause"
    assert prev.canvas.upto < prev.model.count
    prev.tick(0.01)  # 1 s of job time at 100x
    assert 0 < prev.canvas.upto < prev.model.count
    assert 0 < prev.slider.value() < SLIDER_STEPS
    prev.tick(1.0)
    assert prev.canvas.upto == prev.model.count
    assert prev.slider.value() == SLIDER_STEPS
    assert prev.play_button.text() == "Play"
    assert not prev.play_timer.isActive()


@pytest.mark.case("UI-12")
def test_pause_and_scrub_while_playing(qtbot: QtBot) -> None:
    prev = _loaded_preview(qtbot)
    prev.slider.setValue(0)
    prev.speed_box.setCurrentIndex(prev.speed_box.findData(1))
    prev.play_button.click()
    assert prev.playback.t_s == 0.0  # not at the end: plays from the scrubber
    prev.slider.setValue(SLIDER_STEPS // 2)  # dragging moves the playhead
    assert prev.playback.t_s == pytest.approx(prev.model.total_s / 2, rel=0.01)
    prev.play_button.click()
    assert prev.play_button.text() == "Play"
    before = prev.canvas.upto
    prev.tick(5.0)
    assert prev.canvas.upto == before  # paused


@pytest.mark.case("UI-12")
def test_new_job_stops_playback(qtbot: QtBot) -> None:
    prev = _loaded_preview(qtbot)
    prev.play_button.click()
    prev.set_model(prev.model)
    assert not prev.playback.playing
    assert prev.play_button.text() == "Play"
