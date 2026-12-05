"""The Batch window: edit, save and load ``.kerfbatch.toml`` and run it through ``BatchRunner``.

The window is widgets only. The list model is :class:`kerf.app.batch_draft.BatchDraft`; the run
uses the same ``BatchRunner`` as ``kerf batch``, so every copy goes through
``JobService.start``. The safety questions are asked once, when the batch starts (the CLI's
``--confirm-safety`` equivalent); ``BatchRunner`` re-acknowledges for each copy because the
controller uses the acknowledgement up with every job. ``BatchRunner`` always pauses before
every copy after the first (owner decision), and that modal question is the operator
checkpoint: ``BatchRunner`` calls it on the worker thread, which waits here while a modal
question is shown on the GUI thread; "No" stops the batch at the copy boundary.
"""

from __future__ import annotations

import threading
from collections.abc import Callable
from pathlib import Path

from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QCloseEvent
from PySide6.QtWidgets import (
    QAbstractItemView,
    QCheckBox,
    QDialog,
    QFileDialog,
    QHBoxLayout,
    QLabel,
    QMessageBox,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from kerf.app.batch import BatchEvent, BatchReport, BatchRunner, load_batch
from kerf.app.batch_draft import ORIGIN_MODES, BatchDraft
from kerf.app.services import JobService
from kerf.core.errors import KerfError
from kerf.gui.controller_bridge import BackgroundCalls
from kerf.gui.machine_panel import ask_safety

COLUMNS = ("Project", "Copies", "Origin", "Prompt between copies")
NO_MACHINE_TEXT = "Connect to the machine first (Machine dock)."


def ask_continue(parent: QWidget | None, message: str) -> bool:
    answer = QMessageBox.question(
        parent,
        "Batch: next copy",
        f"{message}\n\nContinue with the next copy? (No stops the batch here; resume later.)",
    )
    return answer == QMessageBox.StandardButton.Yes


class BatchWindow(QDialog):
    _prompt_requested = Signal(str)
    _finished = Signal()
    _event = Signal(object)  # BatchEvent from the worker thread, queued to the GUI thread
    batch_status = Signal(str)  # Machine dock line; "" means no batch is running

    def __init__(
        self,
        job_service: Callable[[], JobService | None],
        confirm_safety: Callable[[], bool] | None = None,
        stop_machine: Callable[[], None] | None = None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.setWindowTitle("Batch")
        self.resize(720, 420)
        self.job_service = job_service
        self.confirm_safety: Callable[[], bool] = confirm_safety or (lambda: ask_safety(self))
        self.stop_machine = stop_machine
        self.prompt_fn: Callable[[str], bool] = lambda m: ask_continue(self, m)
        self.choose_open: Callable[[], str] = self._dialog_open
        self.choose_save: Callable[[], str] = self._dialog_save
        self.choose_project: Callable[[], str] = self._dialog_project
        self.show_error: Callable[[str], None] = self._warn
        self.draft = BatchDraft()
        self.report: BatchReport | None = None
        self.running = False
        self._stop = threading.Event()
        self._answer = threading.Event()
        self._answer_value = False
        self._bg = BackgroundCalls(self)
        self._loading = False
        self._build()
        self._prompt_requested.connect(self._on_prompt, Qt.ConnectionType.QueuedConnection)
        self._event.connect(self._on_event, Qt.ConnectionType.QueuedConnection)
        self._sync()

    # ------------------------------------------------------------------------------ layout
    def _button(self, name: str, text: str, slot: Callable[[], object]) -> QPushButton:
        b = QPushButton(text)
        b.setObjectName(name)
        b.clicked.connect(lambda _c=False: slot())
        return b

    def _build(self) -> None:
        self.table = QTableWidget(0, len(COLUMNS))
        self.table.setObjectName("batch_table")
        self.table.setHorizontalHeaderLabels(list(COLUMNS))
        self.table.horizontalHeader().setStretchLastSection(True)
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.table.itemChanged.connect(self._on_cell)
        self.open_button = self._button("batch_open", "Open...", lambda: self.open_batch())
        self.save_button = self._button("batch_save", "Save", lambda: self.save_batch())
        self.add_button = self._button("batch_add", "Add project...", lambda: self.add_project())
        self.remove_button = self._button("batch_remove", "Remove", self.remove_selected)
        self.up_button = self._button("batch_up", "Up", lambda: self.move_selected(-1))
        self.down_button = self._button("batch_down", "Down", lambda: self.move_selected(1))
        self.resume_box = QCheckBox("Resume the previous run")
        self.resume_box.setObjectName("batch_resume")
        self.run_button = self._button("batch_run", "Run batch...", self.run_batch)
        self.stop_button = self._button("batch_stop", "Stop", self.stop_batch)
        self.status_label = QLabel("")
        self.status_label.setObjectName("batch_status")
        self.status_label.setWordWrap(True)
        self.path_label = QLabel("(unsaved batch)")
        self.path_label.setObjectName("batch_path")

        def row(*widgets: QWidget) -> QHBoxLayout:
            lay = QHBoxLayout()
            for w in widgets:
                lay.addWidget(w)
            return lay

        root = QVBoxLayout(self)
        root.addWidget(self.path_label)
        root.addWidget(self.table)
        root.addLayout(row(self.add_button, self.remove_button, self.up_button, self.down_button))
        root.addLayout(row(self.open_button, self.save_button))
        root.addLayout(row(self.resume_box, self.run_button, self.stop_button))
        root.addWidget(self.status_label)

    # ------------------------------------------------------------------------------ dialogs
    def _dialog_open(self) -> str:
        name, _ = QFileDialog.getOpenFileName(
            self, "Open batch", "", "Kerf batches (*.kerfbatch.toml)"
        )
        return name

    def _dialog_save(self) -> str:
        name, _ = QFileDialog.getSaveFileName(
            self, "Save batch", "", "Kerf batches (*.kerfbatch.toml)"
        )
        if name and not name.endswith(".kerfbatch.toml"):
            name += ".kerfbatch.toml"
        return name

    def _dialog_project(self) -> str:
        name, _ = QFileDialog.getOpenFileName(self, "Add project", "", "Kerf projects (*.kerf)")
        return name

    # ------------------------------------------------------------------------------ table
    def _warn(self, text: str) -> None:
        QMessageBox.warning(self, "Batch", text)

    def _say(self, text: str) -> None:
        self.status_label.setText(text)

    def _error(self, text: str) -> None:
        self._say(text)
        self.show_error(text)

    def refresh(self) -> None:
        self._loading = True
        try:
            self.table.setRowCount(len(self.draft.items))
            for r, it in enumerate(self.draft.items):
                cells = (it.project, str(it.copies), it.origin_mode or "", it.prompt or "")
                for c, text in enumerate(cells):
                    cell = QTableWidgetItem(text)
                    if c == 0:
                        cell.setFlags(cell.flags() & ~Qt.ItemFlag.ItemIsEditable)
                    self.table.setItem(r, c, cell)
        finally:
            self._loading = False
        path = self.draft.path
        self.path_label.setText(str(path) if path else "(unsaved batch)")
        self._sync()

    def _on_cell(self, cell: QTableWidgetItem) -> None:
        if self._loading or self.running:
            return
        r, c = cell.row(), cell.column()
        text = cell.text().strip()
        try:
            if c == 1:
                if not text.isdigit():
                    raise KerfError(f"copies must be a whole number, not {text!r}")
                self.draft.update(r, copies=int(text))
            elif c == 2:
                if text and text not in ORIGIN_MODES:
                    raise KerfError(f"origin must be one of: {', '.join(ORIGIN_MODES)}")
                if text:
                    self.draft.update(r, origin_mode=text)
                else:
                    self.draft.update(r, clear_origin=True)
            elif c == 3:
                if text:
                    self.draft.update(r, prompt=text)
                else:
                    self.draft.update(r, clear_prompt=True)
        except KerfError as exc:
            self._error(str(exc))
        self.refresh()

    def selected_row(self) -> int:
        rows = self.table.selectionModel().selectedRows()
        return rows[0].row() if rows else -1

    def add_project(self, name: str | None = None) -> None:
        chosen = name if isinstance(name, str) else self.choose_project()
        if not chosen:
            return
        try:
            self.draft.add(str(Path(chosen)))
        except KerfError as exc:
            self._error(str(exc))
        self.refresh()

    def remove_selected(self) -> None:
        r = self.selected_row()
        if r >= 0:
            self.draft.remove(r)
            self.refresh()

    def move_selected(self, delta: int) -> None:
        r = self.selected_row()
        if r >= 0:
            self.refresh_select(self.draft.move(r, delta))

    def refresh_select(self, row: int) -> None:
        self.refresh()
        self.table.selectRow(row)

    # ------------------------------------------------------------------------------ files
    def open_batch(self, name: str | None = None) -> bool:
        chosen = name if isinstance(name, str) else self.choose_open()
        if not chosen:
            return False
        try:
            self.draft = BatchDraft.load(Path(chosen))
        except KerfError as exc:
            self._error(str(exc))
            return False
        self.refresh()
        missing = self.draft.missing_projects()
        self._say(
            f"Loaded {len(self.draft.items)} job(s)."
            + (f" Missing projects: {', '.join(missing)}" if missing else "")
        )
        return True

    def save_batch(self, name: str | None = None) -> bool:
        target = name if isinstance(name, str) else None
        if target is None:
            target = str(self.draft.path) if self.draft.path else self.choose_save()
        if not target:
            return False
        try:
            self.draft.save(Path(target))
        except KerfError as exc:
            self._error(str(exc))
            return False
        self.refresh()
        self._say(f"Saved {Path(target).name}.")
        return True

    # ------------------------------------------------------------------------------ run
    def _sync(self) -> None:
        idle = not self.running
        for w in (
            self.open_button,
            self.save_button,
            self.add_button,
            self.remove_button,
            self.up_button,
            self.down_button,
            self.resume_box,
        ):
            w.setEnabled(idle)
        self.run_button.setEnabled(idle and bool(self.draft.items))
        self.stop_button.setEnabled(self.running)
        self.table.setEnabled(idle)

    def run_batch(self) -> bool:
        """Save, validate, ask the safety questions once, then run on a worker thread."""
        if self.running:
            return False
        jobs = self.job_service()
        if jobs is None:
            self._error(NO_MACHINE_TEXT)
            return False
        if not self.draft.items:
            self._error("The batch has no jobs.")
            return False
        if not self.save_batch():  # the runner reads the file: run what is on disk
            return False
        path = self.draft.path
        assert path is not None
        try:
            load_batch(path)  # every project loads and validates before any question or motion
        except KerfError as exc:
            self._error(str(exc))
            return False
        if not self.confirm_safety():
            self._say("Batch not started: safety questions were not confirmed.")
            return False
        resume = self.resume_box.isChecked()
        runner = BatchRunner(
            path,
            jobs,
            self._prompt_from_worker,
            confirm_safety=True,
            on_event=self._event.emit,
        )
        self.running = True
        self.report = None
        self._stop.clear()
        self._say("Running...")
        self._sync()
        self._bg.submit(lambda: runner.run(resume=resume), self._done, self._failed)
        return True

    def _prompt_from_worker(self, message: str) -> bool:
        """Runs on the worker thread: ask on the GUI thread and wait for the operator."""
        if self._stop.is_set():
            return False
        self._answer.clear()
        self._answer_value = False
        self._prompt_requested.emit(message)
        while not self._answer.wait(0.1):
            if self._stop.is_set():
                return False
        return self._answer_value and not self._stop.is_set()

    def _on_prompt(self, message: str) -> None:
        try:
            self._answer_value = bool(self.prompt_fn(message))
        finally:
            self._answer.set()

    def _on_event(self, ev: BatchEvent) -> None:
        if not self.running:
            return  # a late event after the batch ended must not bring the line back
        where = f"copy {ev.copy_index + 1} of {ev.copies}"
        if ev.kind == "waiting":
            text = f"Batch: waiting for you before {where}"
        else:
            text = f"Batch: job {ev.job_index + 1} of {ev.jobs} ({ev.project}), {where}"
        self.batch_status.emit(text)

    def _done(self, report: BatchReport) -> None:
        self.running = False
        self.batch_status.emit("")
        self.report = report
        if report.aborted:
            self._say(
                f"Stopped at a copy boundary after {report.executed} copy(ies); "
                "tick Resume to continue."
            )
        else:
            self._say(f"Batch complete: {report.executed} copy(ies) run.")
        self._sync()
        self._finished.emit()

    def _failed(self, exc: BaseException) -> None:
        self.running = False
        self.batch_status.emit("")
        self._error(f"Batch failed: {exc}" if isinstance(exc, KerfError) else f"Batch error: {exc}")
        self._sync()
        self._finished.emit()

    def stop_batch(self) -> None:
        """Stop the running copy (controller stop) and the batch at this boundary."""
        self._stop.set()
        if self.stop_machine is not None:
            self.stop_machine()

    def closeEvent(self, event: QCloseEvent) -> None:  # noqa: N802
        if self.running:
            self.stop_batch()
        super().closeEvent(event)
