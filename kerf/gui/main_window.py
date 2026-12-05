"""The main window: canvas in the middle, docks around it, menus bound to the command registry."""

from __future__ import annotations

import uuid
from collections.abc import Callable
from datetime import UTC, datetime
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

from kerf.app.commands import REGISTRY
from kerf.app.context import AppContext
from kerf.app.services import DocumentService
from kerf.core.assets import AssetStore
from kerf.core.document import CutSettings, Document, Layer
from kerf.core.errors import KerfError
from kerf.core.project import load_project, save_project
from kerf.core.units import Unit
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

    def save_project_to(self, path: Path) -> None:
        save_project(self.service.document, self.service.assets, Path(path))
        self.path = Path(path)
        self.undo_stack.setClean()
        self._update_title()

    def _load(self, doc: Document, assets: AssetStore, path: Path | None) -> None:
        self.undo_stack.clear()
        self.path = path
        self.service.replace(doc, assets)
        self.scene.assets = assets
        self.scene.load(doc)
        self.undo_stack.setClean()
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

    def closeEvent(self, event: QCloseEvent) -> None:  # noqa: N802
        self.machine_panel.shutdown()
        super().closeEvent(event)

    def _guard(self, fn: Callable[[], None]) -> None:
        try:
            fn()
        except KerfError as exc:
            QMessageBox.warning(self, "Kerf", str(exc))
