"""The main window: canvas in the middle, docks around it, menus bound to the command registry."""

from __future__ import annotations

import uuid
from collections.abc import Callable
from datetime import UTC, datetime
from enum import Enum, auto
from pathlib import Path

from PySide6.QtCore import QPointF, Qt
from PySide6.QtGui import QAction, QActionGroup, QCloseEvent, QKeySequence, QShortcut, QUndoStack
from PySide6.QtWidgets import (
    QDockWidget,
    QFileDialog,
    QLabel,
    QMainWindow,
    QMenu,
    QMessageBox,
    QWidget,
)

from kerf.app.autosave import AutosaveStore, RecoveryOffer
from kerf.app.commands import REGISTRY
from kerf.app.context import AppContext
from kerf.app.services import DocumentService
from kerf.app.simulator import VIRTUAL_URL
from kerf.app.workflows import engrave_then_cut
from kerf.core.assets import AssetStore
from kerf.core.document import CutSettings, Document, Layer
from kerf.core.errors import KerfError
from kerf.core.project import load_project, save_project
from kerf.core.units import Unit
from kerf.grbl.fake import FakeGrbl
from kerf.gui.autosave import AutosaveController
from kerf.gui.batch_window import BatchWindow
from kerf.gui.camera_dock import CameraDock
from kerf.gui.canvas import CanvasScene, CanvasWidget
from kerf.gui.console import ConsoleWidget
from kerf.gui.job_wizard import JobWizard
from kerf.gui.layers_panel import LayersPanel
from kerf.gui.machine_panel import MachinePanel
from kerf.gui.material_dialog import run_material_dialog
from kerf.gui.properties import PropertiesPanel
from kerf.gui.rotary_dialog import RotaryDialog
from kerf.gui.signals import GuiSignals
from kerf.gui.simulator_window import SimulatorWindow
from kerf.gui.testgrid_dialog import IntervalTestDialog, TestGridDialog
from kerf.gui.tools import ToolManager
from kerf.gui.undo import DocumentEditor

DOCKS: tuple[tuple[str, str, Qt.DockWidgetArea], ...] = (
    ("layers", "Layers", Qt.DockWidgetArea.RightDockWidgetArea),
    ("properties", "Properties", Qt.DockWidgetArea.RightDockWidgetArea),
    ("machine", "Machine", Qt.DockWidgetArea.LeftDockWidgetArea),
    ("console", "Console", Qt.DockWidgetArea.BottomDockWidgetArea),
    ("camera", "Camera", Qt.DockWidgetArea.LeftDockWidgetArea),
)


def new_document(name: str = "Untitled") -> Document:
    now = datetime.now(UTC)
    layer = Layer(
        id="L1",
        name="Layer 1",
        color="#e03c3c",
        mode="line",
        settings=CutSettings(speed_mm_min=3000, power_max_pct=50),
    )
    return Document(id=uuid.uuid4(), name=name, layers=[layer], created_at=now, modified_at=now)


RECENT_MAX = 10  # matches the AppPrefs.recent_files limit


class CloseChoice(Enum):
    SAVE = auto()
    DISCARD = auto()
    CANCEL = auto()


class MainWindow(QMainWindow):
    def __init__(
        self,
        ctx: AppContext,
        doc: Document | None = None,
        assets: AssetStore | None = None,
    ) -> None:
        super().__init__()
        self.ctx = ctx
        self.machine = ctx.machine_profile()
        self.fixture = ctx.fixture(self.machine)
        self.path: Path | None = None
        self.service = DocumentService(doc or new_document(), assets)
        self.editor = DocumentEditor(self.service, QUndoStack(self))
        self.undo_stack = self.editor.stack
        self.signals = GuiSignals(self.service, ctx.unit())
        self.scene = CanvasScene(
            self.machine, self.fixture, self.signals, self.service.assets, self.service.document
        )
        self.canvas = CanvasWidget(self.scene)
        self.setCentralWidget(self.canvas)
        self.docks: dict[str, QDockWidget] = {}
        self._build_docks()
        self._build_menus()
        self.tools = ToolManager(self)
        self.layers_panel.active_layer_changed.connect(self.tools.set_active_layer)
        self.cursor_label = QLabel("")
        self.unit_label = QLabel("")
        self.statusBar().addPermanentWidget(self.cursor_label)
        self.statusBar().addPermanentWidget(self.unit_label)
        self.canvas.view.cursor_moved.connect(self._on_cursor)
        self.signals.unit_changed.connect(self._on_unit)
        self.undo_stack.cleanChanged.connect(self._on_clean_changed)
        self._on_unit(self.signals.unit)
        self._build_rotary_ui()
        self._build_workflow_ui()
        self._update_title()
        self.resize(1280, 800)

    # ------------------------------------------------------------------ docks
    def _build_docks(self) -> None:
        self.layers_panel = LayersPanel(
            self.ctx,
            self.service,
            self.editor,
            self.signals,
            guard=self._guard,
            open_materials=lambda: run_material_dialog(self),
        )
        self.properties_panel = PropertiesPanel(self.scene, self.service, self.editor, self.signals)
        self.machine_panel = MachinePanel(
            self.ctx,
            self.signals,
            self.machine,
            lambda: (self.service.document, self.service.assets),
            open_wizard=self.open_start_wizard,
        )
        self.console = ConsoleWidget(
            self.machine_panel.send_console, self.ctx.data_dir / "console.log"
        )
        self.console_view = self.console.view
        self.machine_panel.bridge.console_lines.connect(self.console.append_lines)
        self.camera_dock = CameraDock(
            self.ctx, self.scene, job_service=lambda: self.machine_panel.jobs
        )
        self.wizard: JobWizard | None = None
        contents: dict[str, QWidget] = {
            "layers": self.layers_panel,
            "properties": self.properties_panel,
            "machine": self.machine_panel,
            "console": self.console,
            "camera": self.camera_dock,
        }
        for key, title, area in DOCKS:
            dock = QDockWidget(title, self)
            dock.setObjectName(f"dock_{key}")
            dock.setWidget(contents[key])
            self.addDockWidget(area, dock)
            self.docks[key] = dock

    # ------------------------------------------------------------------ menus
    def _bind(self, cid: str, slot: Callable[[], None]) -> QAction:
        """An action for registry command ``cid`` (title and shortcut come from the registry)."""
        cmd = REGISTRY[cid]
        action = QAction(cmd.title, self)
        action.setObjectName(f"action_{cid}")
        if cmd.shortcut:
            action.setShortcut(QKeySequence(cmd.shortcut))
        action.triggered.connect(lambda _checked=False: slot())
        self.addAction(action)
        return action

    def _build_menus(self) -> None:
        file_menu = self.menuBar().addMenu("&File")
        for cid, slot in (
            ("project.new", self.new_project),
            ("project.open", self.open_dialog),
            ("project.save", self.save_dialog),
        ):
            file_menu.addAction(self._bind(cid, slot))
        self.recent_menu = file_menu.addMenu("Open &Recent")
        self.recent_menu.setObjectName("menu_recent")
        self.recent_clear_action = QAction("Clear List", self)
        self.recent_clear_action.triggered.connect(self.clear_recent_files)
        self.recent_menu.aboutToShow.connect(self._fill_recent_menu)
        self._fill_recent_menu()
        file_menu.addSeparator()
        quit_action = QAction("Quit", self)
        quit_action.setShortcut(QKeySequence.StandardKey.Quit)
        quit_action.triggered.connect(self.close)
        file_menu.addAction(quit_action)

        edit_menu = self.edit_menu = self.menuBar().addMenu("&Edit")
        self.undo_action = self.undo_stack.createUndoAction(self, "Undo")
        self.undo_action.setShortcut(QKeySequence.StandardKey.Undo)
        self.redo_action = self.undo_stack.createRedoAction(self, "Redo")
        self.redo_action.setShortcut(QKeySequence.StandardKey.Redo)
        edit_menu.addAction(self.undo_action)
        edit_menu.addAction(self.redo_action)

        machine_menu = self.menuBar().addMenu("&Machine")
        panel = self.machine_panel
        for cid, slot in (
            ("job.run", self.open_start_wizard),
            ("job.frame", panel.request_frame),
            ("machine.home", panel.home),
            ("machine.unlock", panel.unlock),
            ("machine.virtual", self.connect_virtual),
            ("registration", self.open_registration),
        ):
            machine_menu.addAction(self._bind(cid, slot))
        stop_action = QAction("Stop", self)
        stop_action.setObjectName("action_job_stop")
        stop_action.triggered.connect(lambda _c=False: panel.stop_job())
        machine_menu.addAction(stop_action)
        # Esc only takes the key while a job runs or is paused (A24); a disabled shortcut
        # leaves Esc to the drawing tools.
        self.esc_shortcut = QShortcut(QKeySequence(Qt.Key.Key_Escape), self)
        self.esc_shortcut.setEnabled(False)
        self.esc_shortcut.activated.connect(panel.esc_stop)
        panel.job_active_changed.connect(self.esc_shortcut.setEnabled)

        view_menu = self.menuBar().addMenu("&View")
        fit = QAction("Zoom to bed", self)
        fit.triggered.connect(self.canvas.view.fit_bed)
        view_menu.addAction(fit)
        grid = QAction("Show grid", self, checkable=True)
        grid.setChecked(True)
        grid.toggled.connect(self.set_grid_visible)
        view_menu.addAction(grid)
        self.unit_actions: dict[Unit, QAction] = {}
        group = QActionGroup(self)
        for unit in Unit:
            act = QAction(f"Units: {unit.value}", self, checkable=True)
            act.setChecked(unit == self.signals.unit)
            act.triggered.connect(lambda _c=False, u=unit: self.set_display_unit(u))
            group.addAction(act)
            view_menu.addAction(act)
            self.unit_actions[unit] = act

    # ------------------------------------------------------------------ rotary
    def _build_rotary_ui(self) -> None:
        """Tools > Rotary setup, the status-bar badge, and the "rotate" jog label."""
        tools = next((a.menu() for a in self.menuBar().actions() if a.text() == "&Tools"), None)
        if not isinstance(tools, QMenu):
            tools = self.menuBar().addMenu("&Tools")
        tools.addAction(self._bind("rotary.setup", self._show_rotary))
        self.rotary_label = QLabel("")
        self.rotary_label.setObjectName("rotary_badge")
        self.statusBar().addPermanentWidget(self.rotary_label)
        self.rotary_dialog: RotaryDialog | None = None
        self.signals.document_changed.connect(lambda _old, new: self._sync_rotary(new))
        self._sync_rotary(self.service.document)

    def _sync_rotary(self, doc: Document) -> None:
        rot = doc.rotary
        on = rot is not None and rot.enabled
        self.machine_panel.jog_pad.set_y_label("rotate" if on else "Y")
        if rot is not None and on:
            self.rotary_label.setText("Rotary" if rot.calibrated else "Rotary (uncalibrated)")
        else:
            self.rotary_label.setText("")

    def _show_rotary(self) -> None:
        self.open_rotary_dialog()

    def open_rotary_dialog(self) -> RotaryDialog:
        dlg = RotaryDialog(
            self.machine,
            self.editor,
            lambda: self.machine_panel.jobs,
            self.machine_panel.bg,
            self,
            self.machine_panel.track_job,
        )
        self.rotary_dialog = dlg
        dlg.show()
        return dlg

    # ------------------------------------------------------------------ workflows, autosave
    def _build_workflow_ui(self) -> None:
        """Tools > batch window, test grid, interval test, engrave-then-cut; autosave (D-07)."""
        tools = next((a.menu() for a in self.menuBar().actions() if a.text() == "&Tools"), None)
        if not isinstance(tools, QMenu):
            tools = self.menuBar().addMenu("&Tools")
        tools.addAction(self._bind("batch.run", self._show_batch))
        tools.addAction(self._bind("testgrid", self._show_testgrid))
        interval = QAction("Line interval test...", self)
        interval.setObjectName("action_interval_test")
        interval.triggered.connect(lambda _c=False: self.open_interval_test())
        tools.addAction(interval)
        order = QAction("Engrave before cut", self)
        order.setObjectName("action_engrave_then_cut")
        order.triggered.connect(lambda _c=False: self.apply_engrave_then_cut())
        tools.addAction(order)
        self.batch_window: BatchWindow | None = None
        self.simulator_window: SimulatorWindow | None = None
        self._sim_pending = False
        self.machine_panel.connection_changed.connect(self._on_connection)
        self.recovery_prompt: Callable[[RecoveryOffer], bool] = self._ask_recovery
        self.autosave = AutosaveController(
            AutosaveStore(self.ctx.data_dir),
            self.service,
            self.signals,
            lambda: self.path,
            self.ctx.prefs().autosave_s,
            lambda text: self.statusBar().showMessage(text, 8000),
            parent=self,
        )

    def connect_virtual(self) -> None:
        """Connect the Machine dock to the in-process simulator and show the Virtual A5 window.

        Jobs still go through the Machine dock's JobService (preflight and safety ack)."""
        panel = self.machine_panel
        if panel.session is None:
            self._sim_pending = True
            panel.connect_machine(VIRTUAL_URL)
        elif isinstance(panel.session.transport, FakeGrbl):
            self._attach_simulator()
        else:
            self.statusBar().showMessage("Disconnect from the machine first.", 8000)

    def _on_connection(self, connected: bool) -> None:
        if not connected:
            self._sim_pending = False
            if self.simulator_window is not None:
                self.simulator_window.detach()
        elif self._sim_pending:
            self._sim_pending = False
            self._attach_simulator()

    def _attach_simulator(self) -> None:
        session = self.machine_panel.session
        fake = session.transport if session is not None else None
        if not isinstance(fake, FakeGrbl):
            return
        if self.simulator_window is None:
            self.simulator_window = SimulatorWindow(self.machine, self)
        self.simulator_window.attach(fake)
        self.simulator_window.show()
        self.simulator_window.raise_()

    def _show_batch(self) -> None:
        self.open_batch_window()

    def _show_testgrid(self) -> None:
        self.open_testgrid()

    def open_batch_window(self) -> BatchWindow:
        win = BatchWindow(
            lambda: self.machine_panel.jobs,
            self.machine_panel.confirm_safety,
            self.machine_panel.stop_job,
            self,
        )
        win.batch_status.connect(self.machine_panel.set_batch_status)
        self.batch_window = win
        win.show()
        return win

    def open_testgrid(self) -> TestGridDialog:
        dlg = TestGridDialog(self.editor, self)
        self.testgrid_dialog = dlg
        dlg.show()
        return dlg

    def open_interval_test(self) -> IntervalTestDialog:
        dlg = IntervalTestDialog(self.editor, self)
        self.interval_dialog = dlg
        dlg.show()
        return dlg

    def apply_engrave_then_cut(self) -> None:
        doc = engrave_then_cut(self.service.document)
        if doc is not self.service.document:
            self.editor.set_layers(doc.layers, "Engrave before cut")

    def _ask_recovery(self, offer: RecoveryOffer) -> bool:
        when = datetime.fromtimestamp(offer.written_at).strftime("%Y-%m-%d %H:%M")
        what = offer.source.name if offer.source else "an unsaved project"
        answer = QMessageBox.question(
            self,
            "Recover work",
            f"Kerf found an autosave of {what} ({offer.name}) from {when}, newer than the "
            "saved file. Recover it?",
        )
        return answer == QMessageBox.StandardButton.Yes

    def offer_recovery(self) -> bool:
        """Offer each pending autosave (newest first); accept one, discard the declined."""
        store = self.autosave.store
        for offer in store.pending()[:5]:
            if not self.recovery_prompt(offer):
                store.discard_key(offer.key)
                continue
            try:
                doc, assets = store.load(offer)
            except KerfError as exc:
                store.discard_key(offer.key)
                QMessageBox.warning(self, "Kerf", f"The autosave cannot be read: {exc}")
                continue
            self._load(doc, assets, offer.source)
            self.undo_stack.resetClean()  # differs from the saved file until saved
            self._update_title()
            self.autosave.touch()
            self.autosave.flush()
            return True
        return False

    # ------------------------------------------------------------------ view state
    def set_grid_visible(self, visible: bool) -> None:
        self.scene.show_grid = visible
        self.scene.invalidate()

    def set_display_unit(self, unit: Unit) -> None:
        """Switch the display unit (rulers, grid, read-outs) and remember it; model untouched."""
        prefs = self.ctx.prefs()
        if prefs.display_unit != unit.value:
            self.ctx.config.save_prefs(prefs.model_copy(update={"display_unit": unit.value}))
        self.signals.set_unit(unit)

    def _on_unit(self, unit: Unit) -> None:
        self.unit_label.setText(f"Units: {unit.value}")
        self.unit_actions[unit].setChecked(True)
        self.cursor_label.setText(self.canvas.format_point(QPointF(0.0, 0.0)))

    def _on_cursor(self, pt: QPointF) -> None:
        self.cursor_label.setText(self.canvas.format_point(pt))

    def _on_clean_changed(self, _clean: bool) -> None:
        self._update_title()

    def _update_title(self) -> None:
        name = self.path.name if self.path else self.service.document.name
        self.setWindowTitle(f"{name}[*] - Kerf")
        self.setWindowModified(not self.undo_stack.isClean())

    # ------------------------------------------------------------------ project files
    def new_project(self) -> None:
        self._load(new_document(), AssetStore(), None)

    def open_project(self, path: Path) -> None:
        doc, assets = load_project(Path(path))
        self._load(doc, assets, Path(path))
        self._remember_recent(Path(path))

    def save_project_to(self, path: Path) -> None:
        save_project(self.service.document, self.service.assets, Path(path))
        self.autosave.discard(self.path, Path(path))
        self.path = Path(path)
        self.undo_stack.setClean()
        self._update_title()
        self._remember_recent(Path(path))

    # ------------------------------------------------------------------ recent files
    def _remember_recent(self, path: Path) -> None:
        """Put ``path`` first in the recent list: no duplicates, at most RECENT_MAX entries."""
        entry = str(path.resolve())
        prefs = self.ctx.prefs()
        recent = [entry, *(p for p in prefs.recent_files if p != entry)][:RECENT_MAX]
        if recent != prefs.recent_files:
            self.ctx.config.save_prefs(prefs.model_copy(update={"recent_files": recent}))

    def clear_recent_files(self) -> None:
        prefs = self.ctx.prefs()
        if prefs.recent_files:
            self.ctx.config.save_prefs(prefs.model_copy(update={"recent_files": []}))
        self._fill_recent_menu()

    def _fill_recent_menu(self) -> None:
        """Rebuild File > Open Recent from the prefs, leaving out files that no longer exist."""
        menu = self.recent_menu
        menu.clear()
        existing = [p for p in self.ctx.prefs().recent_files if Path(p).is_file()]
        for i, entry in enumerate(existing, start=1):
            action = menu.addAction(f"&{i % 10} {Path(entry).name}")
            action.setData(entry)
            action.setStatusTip(entry)
            action.setToolTip(entry)
            action.triggered.connect(lambda _checked=False, p=entry: self._open_recent(Path(p)))
        if existing:
            menu.addSeparator()
        menu.addAction(self.recent_clear_action)
        self.recent_clear_action.setEnabled(bool(existing))

    def _open_recent(self, path: Path) -> None:
        self._guard(lambda: self.open_project(path))

    def _load(self, doc: Document, assets: AssetStore, path: Path | None) -> None:
        self.autosave.discard(self.path)
        self.undo_stack.clear()
        self.path = path
        self.service.replace(doc, assets)
        self.scene.assets = assets
        self.scene.load(doc)
        self.undo_stack.setClean()
        self.autosave.mark_clean()
        self._update_title()

    def open_dialog(self) -> None:
        name, _ = QFileDialog.getOpenFileName(self, "Open project", "", "Kerf projects (*.kerf)")
        if name:
            self._guard(lambda: self.open_project(Path(name)))

    def save_dialog(self) -> None:
        path = self.path
        if path is None:
            name, _ = QFileDialog.getSaveFileName(
                self, "Save project", "", "Kerf projects (*.kerf)"
            )
            if not name:
                return
            path = Path(name if name.endswith(".kerf") else name + ".kerf")
        target = path
        self._guard(lambda: self.save_project_to(target))

    # ------------------------------------------------------------------ machine
    def open_start_wizard(self) -> None:
        jobs = self.machine_panel.jobs
        if jobs is None:
            QMessageBox.information(self, "Kerf", "Connect to the machine first.")
            return
        wiz = JobWizard(jobs, self.machine_panel.document_source, self.machine_panel.bg, self)
        wiz.started.connect(self.machine_panel.track_job)
        self.wizard = wiz
        wiz.open()

    def open_registration(self) -> None:
        from kerf.gui.registration_dialog import RegistrationDialog

        dlg = RegistrationDialog(
            self.service,
            self.editor,
            self.machine_panel,
            self.camera_dock.service,
            self.canvas.view,
            self,
        )
        self.registration_dialog = dlg
        dlg.show()

    def _ask_unsaved(self) -> CloseChoice:
        """Ask what to do with unsaved edits (a seam: tests replace it)."""
        box = QMessageBox(self)
        box.setIcon(QMessageBox.Icon.Warning)
        box.setWindowTitle("Kerf")
        box.setText("This project has unsaved changes.")
        box.setStandardButtons(
            QMessageBox.StandardButton.Save
            | QMessageBox.StandardButton.Discard
            | QMessageBox.StandardButton.Cancel
        )
        box.setDefaultButton(QMessageBox.StandardButton.Save)
        box.setEscapeButton(QMessageBox.StandardButton.Cancel)
        result = box.exec()
        if result == QMessageBox.StandardButton.Save:
            return CloseChoice.SAVE
        if result == QMessageBox.StandardButton.Discard:
            return CloseChoice.DISCARD
        return CloseChoice.CANCEL

    def _ask_close_during_job(self) -> bool:
        """True when the user agrees to stop the running job by closing (a seam)."""
        answer = QMessageBox.question(
            self,
            "Kerf",
            "A job is running. Closing stops it. Close anyway?",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        return answer == QMessageBox.StandardButton.Yes

    def _save_for_close(self) -> bool:
        """Run the normal save; True only if the project is clean afterwards."""
        self.save_dialog()
        return self.undo_stack.isClean()

    def closeEvent(self, event: QCloseEvent) -> None:  # noqa: N802
        if self.machine_panel.job_active() and not self._ask_close_during_job():
            event.ignore()
            return
        discard = False
        if not self.undo_stack.isClean():
            choice = self._ask_unsaved()
            if choice is CloseChoice.CANCEL or (
                choice is CloseChoice.SAVE and not self._save_for_close()
            ):
                event.ignore()
                return
            discard = choice is CloseChoice.DISCARD
        if self.batch_window is not None:
            self.batch_window.close()
        if self.simulator_window is not None:
            self.simulator_window.close()
        if discard or self.undo_stack.isClean():
            self.autosave.discard(self.path)  # saved or deliberately dropped: nothing to recover
        self.autosave.stop()
        self.machine_panel.shutdown()
        super().closeEvent(event)

    def _guard(self, fn: Callable[[], None]) -> None:
        try:
            fn()
        except KerfError as exc:
            QMessageBox.warning(self, "Kerf", str(exc))
