"""The Machine dock: connect, DRO, home/unlock, jog, origin, go-to, frame, fire, run/pause/stop.

Everything slow runs off the GUI thread (connect and disconnect on a worker, planning inside
``JobService``); the controller itself is non-blocking. A job is only ever started through
``JobService.start`` (the wizard); this panel never calls ``Controller.run_job``. Stop and Esc go
straight to ``Controller.stop()``.
"""

from __future__ import annotations

import contextlib
from collections.abc import Callable
from concurrent.futures import Future
from typing import Any

from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QKeySequence, QShortcut
from PySide6.QtWidgets import (
    QComboBox,
    QDoubleSpinBox,
    QFormLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QProgressBar,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from kerf.app.context import AppContext
from kerf.app.services import JobOptions, JobService, MachineSession, RunningJob
from kerf.core.assets import AssetStore
from kerf.core.document import Document
from kerf.core.errors import KerfError
from kerf.core.geometry import Pt
from kerf.core.machine import MachineProfile
from kerf.core.units import Unit, format_length, parse_length
from kerf.grbl.controller import Controller, ControllerState, JobFinished
from kerf.grbl.ports import PREFERRED_IDS, PortInfo
from kerf.grbl.protocol import StatusReport
from kerf.gui.controller_bridge import BackgroundCalls, ControllerBridge
from kerf.gui.jog_pad import JogPad
from kerf.gui.signals import GuiSignals

DocumentSource = Callable[[], tuple[Document, AssetStore]]
_CONNECTED = (
    ControllerState.READY,
    ControllerState.RUNNING,
    ControllerState.PAUSED,
    ControllerState.ALARM,
)
_BUSY = (ControllerState.RUNNING, ControllerState.PAUSED)


def rank_ports(ports: list[PortInfo]) -> list[PortInfo]:
    """CH340 and CP210x bridges first, the rest by device name."""

    def key(p: PortInfo) -> tuple[int, str]:
        pref = p.vid is not None and p.pid is not None and (p.vid, p.pid) in PREFERRED_IDS
        return (0 if pref else 1, p.device)

    return sorted(ports, key=key)


def format_eta(seconds: float) -> str:
    s = max(0, round(seconds))
    return f"{s // 60}:{s % 60:02d}"


def ask_safety(parent: QWidget | None) -> bool:
    answer = QMessageBox.question(
        parent,
        "Laser safety",
        "Wearing eyewear rated for the laser wavelength, work area clear, and you will stay "
        "present while the laser is on?",
    )
    return answer == QMessageBox.StandardButton.Yes


class MachinePanel(QWidget):
    job_active_changed = Signal(bool)  # RUNNING or PAUSED
    connection_changed = Signal(bool)
    message = Signal(str)
    _future_error = Signal(str)

    def __init__(
        self,
        ctx: AppContext,
        signals: GuiSignals,
        machine: MachineProfile,
        document_source: DocumentSource,
        open_wizard: Callable[[], None] | None = None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.ctx = ctx
        self.signals = signals
        self.machine = machine
        self.document_source = document_source
        self.open_wizard = open_wizard
        self.confirm_safety: Callable[[], bool] = lambda: ask_safety(self)
        self.bridge = ControllerBridge(self)
        self.bg = BackgroundCalls(self)
        self.session: MachineSession | None = None
        self.jobs: JobService | None = None
        self._connecting = False
        self._firing = False
        self._job: RunningJob | None = None
        self._last_report: StatusReport | None = None
        self._build()
        self.bridge.state_changed.connect(self._on_state)
        self.bridge.status.connect(self._on_status)
        self.bridge.progress.connect(lambda _i: self._update_progress())
        self.bridge.job_finished.connect(self._on_job_finished)
        self.bridge.alarm.connect(lambda ev: self._say(f"Alarm {ev.code}: {ev.text}"))
        self.bridge.grbl_error.connect(lambda ev: self._say(f"GRBL error {ev.code}: {ev.text}"))
        self.bridge.disconnected.connect(self._on_lost)
        self._future_error.connect(self._say, Qt.ConnectionType.QueuedConnection)
        signals.unit_changed.connect(self._on_unit)
        self.refresh_ports()
        self._sync()

    # ------------------------------------------------------------------------------- layout
    def _button(self, name: str, text: str, slot: Callable[[], None]) -> QPushButton:
        b = QPushButton(text)
        b.setObjectName(name)
        b.clicked.connect(lambda _c=False: slot())
        return b

    def _build(self) -> None:
        unit = self.signals.unit
        prefs = self.ctx.prefs()
        self.port_box = QComboBox()
        self.port_box.setObjectName("machine_port")
        self.port_box.setEditable(True)
        self.refresh_button = self._button("machine_refresh", "Refresh", self.refresh_ports)
        self.connect_button = self._button("machine_connect", "Connect", self.toggle_connection)
        self.state_label = QLabel("Not connected")
        self.state_label.setObjectName("machine_state")
        self.dro_x = QLabel("-")
        self.dro_x.setObjectName("machine_dro_x")
        self.dro_y = QLabel("-")
        self.dro_y.setObjectName("machine_dro_y")
        self.home_button = self._button("machine_home", "Home", self.home)
        self.unlock_button = self._button("machine_unlock", "Unlock", self.unlock)
        self.origin_button = self._button("machine_origin", "Set origin", self.set_origin)
        self.jog_pad = JogPad(prefs.jog_steps_mm, unit)
        self.jog_pad.setObjectName("machine_jog")
        self.jog_pad.jog.connect(self.jog)
        self.goto_x = QLineEdit()
        self.goto_x.setObjectName("machine_goto_x")
        self.goto_y = QLineEdit()
        self.goto_y.setObjectName("machine_goto_y")
        self.goto_button = self._button("machine_goto", "Go to", self.go_to_fields)
        self.frame_button = self._button("machine_frame", "Frame", self.request_frame)
        self.fire_pct = QDoubleSpinBox()
        self.fire_pct.setObjectName("machine_fire_pct")
        self.fire_pct.setRange(0.1, max(self.machine.fire_max_pct, 0.1))
        self.fire_pct.setSingleStep(0.1)
        self.fire_pct.setSuffix(" %")
        self.fire_pct.setValue(min(1.0, max(self.machine.fire_max_pct, 0.1)))
        self.fire_button = QPushButton("Hold to fire")
        self.fire_button.setObjectName("machine_fire")
        self.fire_button.pressed.connect(self.begin_fire)
        self.fire_button.released.connect(self.end_fire)
        self.run_button = self._button("machine_run", "Start job...", self.run_job)
        self.pause_button = self._button("machine_pause", "Pause", self.toggle_pause)
        self.stop_button = self._button("machine_stop", "Stop", self.stop_job)
        self.progress_bar = QProgressBar()
        self.progress_bar.setObjectName("machine_progress")
        self.progress_bar.setRange(0, 100)
        self.eta_label = QLabel("")
        self.eta_label.setObjectName("machine_eta")
        self.message_label = QLabel("")
        self.message_label.setObjectName("machine_message")
        self.message_label.setWordWrap(True)

        def row(*widgets: QWidget) -> QHBoxLayout:
            lay = QHBoxLayout()
            for w in widgets:
                lay.addWidget(w)
            return lay

        self.goto_x_label = QLabel("")
        self.goto_y_label = QLabel("")
        form = QFormLayout()
        form.addRow(self.goto_x_label, self.goto_x)
        form.addRow(self.goto_y_label, self.goto_y)
        root = QVBoxLayout(self)
        root.addLayout(row(self.port_box, self.refresh_button, self.connect_button))
        root.addWidget(self.state_label)
        root.addLayout(row(QLabel("X"), self.dro_x, QLabel("Y"), self.dro_y))
        root.addLayout(row(self.home_button, self.unlock_button, self.origin_button))
        root.addWidget(self.jog_pad)
        root.addLayout(form)
        root.addWidget(self.goto_button)
        root.addLayout(row(self.frame_button, self.fire_pct, self.fire_button))
        root.addLayout(row(self.run_button, self.pause_button, self.stop_button))
        self.batch_label = QLabel("")
        self.batch_label.setObjectName("machine_batch_status")
        self.batch_label.setWordWrap(True)
        self.batch_label.hide()
        root.addWidget(self.batch_label)
        root.addWidget(self.progress_bar)
        root.addWidget(self.eta_label)
        root.addWidget(self.message_label)
        root.addStretch(1)
        self.pause_shortcut = QShortcut(QKeySequence(Qt.Key.Key_Space), self)
        self.pause_shortcut.setContext(Qt.ShortcutContext.WidgetWithChildrenShortcut)
        self.pause_shortcut.activated.connect(self.toggle_pause)
        self.pause_shortcut.setEnabled(False)
        self.home_button.setToolTip("" if self.machine.has_homing else "No homing switches")
        self._on_unit(unit)

    # ------------------------------------------------------------------------------- helpers
    @property
    def controller(self) -> Controller | None:
        return self.session.controller if self.session is not None else None

    def _say(self, text: str) -> None:
        self.message_label.setText(text)
        self.message.emit(text)

    def _guard(self, fn: Callable[[], Any], what: str = "") -> bool:
        try:
            fn()
        except (KerfError, ValueError) as exc:
            self._say(f"{what}: {exc}" if what else str(exc))
            return False
        return True

    def _watch(self, fut: Future[Any], what: str) -> None:
        def done(f: Future[Any]) -> None:  # runs on the controller thread: emit a signal only
            if f.cancelled():
                return
            exc = f.exception()
            if exc is not None:
                self._future_error.emit(f"{what}: {exc}")

        fut.add_done_callback(done)

    def _state(self) -> ControllerState | None:
        c = self.controller
        return c.state if c is not None else None

    def job_active(self) -> bool:
        """A job is RUNNING or PAUSED."""
        return self._state() in _BUSY

    def _sync(self) -> None:
        state = self._state()
        connected = state in _CONNECTED
        ready = state is ControllerState.READY
        busy = state in _BUSY
        self.connect_button.setText("Disconnect" if connected or self._connecting else "Connect")
        self.connect_button.setEnabled(not self._connecting)
        self.port_box.setEnabled(not connected and not self._connecting)
        self.state_label.setText(
            "Not connected" if state is None else f"{state.value.capitalize()}"
        )
        self.home_button.setEnabled(connected and not busy and self.machine.has_homing)
        self.unlock_button.setEnabled(connected and not busy)
        for w in (
            self.origin_button,
            self.jog_pad,
            self.goto_button,
            self.goto_x,
            self.goto_y,
            self.frame_button,
            self.run_button,
        ):
            w.setEnabled(ready)
        self.fire_button.setEnabled(ready and self.machine.fire_max_pct > 0)
        self.fire_pct.setEnabled(ready and self.machine.fire_max_pct > 0)
        self.pause_button.setEnabled(busy)
        self.pause_button.setText("Resume" if state is ControllerState.PAUSED else "Pause")
        self.stop_button.setEnabled(connected)
        self.pause_shortcut.setEnabled(busy)

    # ------------------------------------------------------------------------------- ports
    def refresh_ports(self) -> None:
        current = self.port_box.currentText()
        ports = rank_ports(list(self.ctx.list_ports()))
        self.port_box.clear()
        for p in ports:
            preferred = p.vid is not None and p.pid is not None and (p.vid, p.pid) in PREFERRED_IDS
            label = f"{p.device} - {p.description}" if p.description else p.device
            self.port_box.addItem(label + (" (GRBL USB bridge)" if preferred else ""), p.device)
        last = self.ctx.prefs().last_port
        want = current or last
        if want is not None:
            i = self.port_box.findData(want)
            if i >= 0:
                self.port_box.setCurrentIndex(i)
            elif not ports:
                self.port_box.setEditText(want)

    def selected_port(self) -> str:
        text = self.port_box.currentText()
        i = self.port_box.currentIndex()
        if i >= 0 and self.port_box.itemText(i) == text:
            return str(self.port_box.itemData(i))
        return text.strip()

    # ------------------------------------------------------------------------------- connect
    def toggle_connection(self) -> None:
        if self.session is not None:
            self.disconnect_machine()
        else:
            self.connect_machine()

    def connect_machine(self, port: str | None = None) -> None:
        port = port or self.selected_port()
        if not port:
            self._say("Pick a serial port first.")
            return
        if self.session is not None or self._connecting:
            return
        session = MachineSession(self.ctx, port, self.machine, on_event=self.bridge.post)
        self._connecting = True
        self._say(f"Connecting to {port}...")
        self._sync()

        def ok(_s: Any) -> None:
            self._connecting = False
            self.session = session
            self.jobs = JobService(self.ctx, session)
            prefs = self.ctx.prefs()
            if prefs.last_port != port:
                self.ctx.config.save_prefs(prefs.model_copy(update={"last_port": port}))
            self._say(f"Connected to {port}.")
            self._sync()
            self.connection_changed.emit(True)

        def failed(exc: BaseException) -> None:
            self._connecting = False
            self._say(f"Cannot connect: {exc}")
            self._sync()

        self.bg.submit(session.__enter__, ok, failed)

    def disconnect_machine(self) -> None:
        session = self.session
        if session is None:
            return
        self.end_fire()
        self._connecting = True  # blocks a second click until the worker is done
        self._sync()

        def done(_r: Any) -> None:
            self._connecting = False
            self._cleanup("Disconnected.")

        self.bg.submit(lambda: session.__exit__(None, None, None), done, lambda _e: done(None))

    def set_batch_status(self, text: str) -> None:
        """Show the Batch window's progress line; empty text (or no machine) hides it."""
        if not text or self.session is None:
            self.batch_label.clear()
            self.batch_label.hide()
            return
        self.batch_label.setText(text)
        self.batch_label.show()

    def _on_lost(self, reason: str) -> None:
        if self.session is not None and not self._connecting:
            self._cleanup(f"Connection lost: {reason}")

    def _cleanup(self, text: str) -> None:
        self.session = None
        self.jobs = None
        self._job = None
        self._firing = False
        self.set_batch_status("")
        self.dro_x.setText("-")
        self.dro_y.setText("-")
        self._say(text)
        self._sync()
        self.job_active_changed.emit(False)
        self.connection_changed.emit(False)

    def shutdown(self) -> None:
        """Window closing: laser off and disconnect (blocking is fine here), stop workers."""
        session = self.session
        if session is not None:
            with contextlib.suppress(Exception):
                self.end_fire()
                session.__exit__(None, None, None)
            self.session = None
            self.jobs = None
        self.bg.shutdown()

    # ------------------------------------------------------------------------------- events
    def _on_state(self, state: ControllerState) -> None:
        self._sync()
        self.job_active_changed.emit(state in _BUSY)

    def _on_status(self, report: StatusReport) -> None:
        self._last_report = report
        self._show_position(report)
        self._update_progress()

    def _on_unit(self, unit: Unit) -> None:
        self.jog_pad.set_unit(unit)
        self.goto_x_label.setText(f"Go to X ({unit.value})")
        self.goto_y_label.setText(f"Go to Y ({unit.value})")
        if self._last_report is not None:
            self._show_position(self._last_report)

    def _show_position(self, report: StatusReport) -> None:
        pos = report.wpos
        if pos is None and report.mpos is not None and self.session is not None:
            wco = report.wco or self.session.log.wco
            if wco is not None:
                pos = Pt(report.mpos.x - wco.x, report.mpos.y - wco.y)
        if pos is None:
            return
        unit = self.signals.unit
        self.dro_x.setText(format_length(pos.x, unit))
        self.dro_y.setText(format_length(pos.y, unit))

    # ------------------------------------------------------------------------------- commands
    def home(self) -> None:
        c = self.controller
        if c is not None:
            self._guard(lambda: self._watch(c.home(), "Home"), "Home")

    def unlock(self) -> None:
        c = self.controller
        if c is not None:
            self._guard(lambda: self._watch(c.unlock(), "Unlock"), "Unlock")

    def set_origin(self) -> None:
        c = self.controller
        if c is not None:
            self._guard(lambda: self._watch(c.set_work_origin(), "Set origin"), "Set origin")

    def jog(self, dx: float, dy: float) -> None:
        c = self.controller
        if c is not None:
            self._guard(lambda: c.jog(dx, dy, self.ctx.prefs().jog_feed_mm_min), "Jog")

    def go_to_fields(self) -> None:
        unit = self.signals.unit
        try:
            x = parse_length(self.goto_x.text(), unit)
            y = parse_length(self.goto_y.text(), unit)
        except ValueError as exc:
            self._say(f"Go to: {exc}")
            return
        self.go_to(x, y)

    def go_to(self, x_mm: float, y_mm: float) -> None:
        c = self.controller
        if c is not None:
            feed = self.ctx.prefs().jog_feed_mm_min
            self._guard(lambda: self._watch(c.go_to(x_mm, y_mm, feed), "Go to"), "Go to")

    def send_console(self, line: str) -> None:
        c = self.controller
        if c is None:
            raise KerfError("not connected")
        self._watch(c.send_command(line), "Console")

    # -- frame (through JobService.frame; the gate there checks ack and preflight)
    def request_frame(self) -> None:
        jobs, c = self.jobs, self.controller
        if jobs is None or c is None:
            return
        if not c.safety_ack:
            if not self.confirm_safety():
                return
            c.set_safety_ack(True)
        doc, assets = self.document_source()

        def work() -> object:
            return jobs.frame(doc, assets, JobOptions(), confirm_safety=True)

        self._say("Framing...")
        self.bg.submit(
            work,
            lambda r: self._watch(r[1], "Frame"),
            lambda exc: self._say(f"Frame: {exc}"),
        )

    # -- hold to fire (clamped by the controller to fire_max_pct and fire_max_s)
    def begin_fire(self, pct: float | None = None) -> None:
        c = self.controller
        if c is None or self._firing:
            return
        if not c.safety_ack:
            if not self.confirm_safety():
                return
            c.set_safety_ack(True)
        power = self.fire_pct.value() if pct is None else pct
        if self._guard(lambda: c.fire(power, self.machine.fire_max_s), "Fire"):
            self._firing = True

    def end_fire(self) -> None:
        c = self.controller
        if self._firing and c is not None:
            self._firing = False
            c.fire_off()

    # -- run / pause / stop
    def run_job(self) -> None:
        if self.open_wizard is not None:
            self.open_wizard()

    def track_job(self, running: RunningJob) -> None:
        """Show progress and ETA for a job the wizard started through ``JobService.start``."""
        self._job = running
        self.progress_bar.setValue(0)
        self._update_progress()

    def toggle_pause(self) -> None:
        c = self.controller
        if c is None:
            return
        if c.state is ControllerState.PAUSED:
            c.resume()
        elif c.state is ControllerState.RUNNING:
            c.pause()

    def stop_job(self) -> None:
        """Stop and Esc: straight to ``Controller.stop()`` (non-blocking)."""
        c = self.controller
        if c is not None:
            self._firing = False
            c.stop()

    def esc_stop(self) -> None:
        """Esc stops only while a job runs or is paused (A24); the Stop button is always live."""
        if self._state() in _BUSY:
            self.stop_job()

    def _update_progress(self) -> None:
        job = self._job
        if job is None:
            return
        acked, total = job.handle.progress()
        total = total or job.lines or 1
        frac = min(1.0, acked / total)
        self.progress_bar.setValue(round(frac * 100))
        self.eta_label.setText(f"ETA {format_eta(job.plan.est_seconds * (1.0 - frac))}")

    def _on_job_finished(self, ev: JobFinished) -> None:
        if self._job is not None and ev.ok:
            self.progress_bar.setValue(100)
        self._job = None
        self.eta_label.setText("")
        self._say("Job finished." if ev.ok else f"Job stopped: {ev.reason}")
