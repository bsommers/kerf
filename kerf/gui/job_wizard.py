"""Start-job wizard: safety acknowledgement, focus, air, preflight, frame, start.

Start stays disabled until every acknowledgement is ticked and the latest preflight has no
blocking issue. Starting goes through ``JobService.start``, which gates again (ack and block
issues) before anything is emitted; the wizard never calls ``Controller.run_job``. Planning and
preflight run on a worker thread.
"""

from __future__ import annotations

from collections.abc import Callable

from PySide6.QtCore import Signal
from PySide6.QtWidgets import (
    QCheckBox,
    QDialog,
    QHBoxLayout,
    QLabel,
    QListWidget,
    QPushButton,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)

from kerf.app.services import (
    IssueLike,
    JobOptions,
    JobService,
    PreparedJob,
    RunningJob,
    emit_lines,
)
from kerf.core.assets import AssetStore
from kerf.core.document import Document
from kerf.core.geometry import Rect
from kerf.gui.controller_bridge import BackgroundCalls
from kerf.gui.preview_window import PreviewWindow

PAGES = ("safety", "focus", "air", "preflight", "start")
ACKS = (
    ("eyewear", "I am wearing eyewear rated for this laser's wavelength."),
    ("air", "Air assist is ready (a pump or compressor is connected)."),
    ("fire", "I will keep fire watch: an extinguisher is within reach."),
    ("present", "I will stay present and watch the machine for the whole job."),
)
FOCUS_TEXT = (
    "This laser has fixed focus. Set the height of the laser head over the material with the "
    "focus gauge before you start. On the honeycomb bed the surface sits 22 mm higher than on "
    "the flat bed, so add 22 mm."
)
AIR_MANUAL_TEXT = "Air assist is switched by hand: turn the air pump on now."
AIR_AUTO_TEXT = "Air assist is switched by the job ({code}). Check that the pump is connected."

DocumentSource = Callable[[], tuple[Document, AssetStore]]


def issue_text(issue: IssueLike) -> str:
    return f"[{issue.severity.upper()}] {issue.code}: {issue.message}"


class JobWizard(QDialog):
    started = Signal(object)  # RunningJob
    checked = Signal()  # a preflight finished and the list is up to date

    def __init__(
        self,
        jobs: JobService,
        document_source: DocumentSource,
        bg: BackgroundCalls | None = None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.setWindowTitle("Start job")
        self.jobs = jobs
        self.document_source = document_source
        self.bg = bg or BackgroundCalls(self)
        self.prepared: PreparedJob | None = None
        self._checking = False
        self._busy = False
        self._did_start = False
        self.preview: PreviewWindow | None = None
        self._build()
        self.show_page("safety")

    # ------------------------------------------------------------------------------- layout
    def _build(self) -> None:
        self.stack = QStackedWidget()
        self.ack_boxes: dict[str, QCheckBox] = {}
        safety = QWidget()
        lay = QVBoxLayout(safety)
        lay.addWidget(QLabel("Laser safety: confirm each item to continue."))
        for key, text in ACKS:
            box = QCheckBox(text)
            box.setObjectName(f"wizard_ack_{key}")
            box.toggled.connect(self._on_ack_changed)
            self.ack_boxes[key] = box
            lay.addWidget(box)
        lay.addStretch(1)
        self.stack.addWidget(safety)

        self.focus_label = QLabel(FOCUS_TEXT)
        self.focus_label.setObjectName("wizard_focus")
        self.focus_label.setWordWrap(True)
        self.stack.addWidget(self.focus_label)

        machine = self.jobs.machine
        text = (
            AIR_MANUAL_TEXT if machine.air == "manual" else AIR_AUTO_TEXT.format(code=machine.air)
        )
        self.air_label = QLabel(text)
        self.air_label.setObjectName("wizard_air")
        self.air_label.setWordWrap(True)
        self.stack.addWidget(self.air_label)

        pre = QWidget()
        lay = QVBoxLayout(pre)
        self.preflight_summary = QLabel("")
        self.preflight_summary.setObjectName("wizard_preflight_summary")
        self.issue_list = QListWidget()
        self.issue_list.setObjectName("wizard_issues")
        self.recheck_button = QPushButton("Check again")
        self.recheck_button.setObjectName("wizard_recheck")
        self.preview_button = QPushButton("Preview...")
        self.preview_button.setObjectName("wizard_preview")
        self.recheck_button.clicked.connect(lambda _c=False: self.recheck())
        self.preview_button.clicked.connect(lambda _c=False: self.open_preview())
        row = QHBoxLayout()
        row.addWidget(self.recheck_button)
        row.addWidget(self.preview_button)
        lay.addWidget(self.preflight_summary)
        lay.addWidget(self.issue_list)
        lay.addLayout(row)
        self.stack.addWidget(pre)

        go = QWidget()
        lay = QVBoxLayout(go)
        self.frame_button = QPushButton("Frame (trace the job outline)")
        self.frame_button.setObjectName("wizard_frame")
        self.start_button = QPushButton("Start")
        self.start_button.setObjectName("wizard_start")
        self.result_label = QLabel("")
        self.result_label.setObjectName("wizard_result")
        self.result_label.setWordWrap(True)
        self.frame_button.clicked.connect(lambda _c=False: self.frame())
        self.start_button.clicked.connect(lambda _c=False: self.start())
        for w in (QLabel("Frame the job to check its position, then start."), self.frame_button):
            lay.addWidget(w)
        lay.addWidget(self.start_button)
        lay.addWidget(self.result_label)
        lay.addStretch(1)
        self.stack.addWidget(go)

        self.back_button = QPushButton("Back")
        self.back_button.setObjectName("wizard_back")
        self.next_button = QPushButton("Next")
        self.next_button.setObjectName("wizard_next")
        self.cancel_button = QPushButton("Cancel")
        self.cancel_button.setObjectName("wizard_cancel")
        self.back_button.clicked.connect(lambda _c=False: self.go_back())
        self.next_button.clicked.connect(lambda _c=False: self.go_next())
        self.cancel_button.clicked.connect(self.reject)
        self.step_label = QLabel("")
        self.step_label.setObjectName("wizard_step")
        nav = QHBoxLayout()
        nav.addWidget(self.cancel_button)
        nav.addStretch(1)
        nav.addWidget(self.back_button)
        nav.addWidget(self.next_button)
        root = QVBoxLayout(self)
        root.addWidget(self.step_label)
        root.addWidget(self.stack, 1)
        root.addLayout(nav)

    # ------------------------------------------------------------------------------- state
    def ack_given(self) -> bool:
        return all(b.isChecked() for b in self.ack_boxes.values())

    def set_ack(self, value: bool) -> None:
        for b in self.ack_boxes.values():
            b.setChecked(value)

    def _on_ack_changed(self, _checked: bool) -> None:
        self.jobs.controller.set_safety_ack(self.ack_given())
        self.prepared = None  # a preflight made under another ack state is stale
        self._update_buttons()

    def blocking_issues(self) -> list[IssueLike]:
        return [i for i in (self.prepared.issues if self.prepared else ()) if i.severity == "block"]

    def can_start(self) -> bool:
        return (
            self.ack_given()
            and self.prepared is not None
            and not self.blocking_issues()
            and not self._checking
            and not self._busy
        )

    def page(self) -> str:
        return PAGES[self.stack.currentIndex()]

    def show_page(self, name: str) -> None:
        self.stack.setCurrentIndex(PAGES.index(name))
        self.step_label.setText(f"Step {PAGES.index(name) + 1} of {len(PAGES)}: {name}")
        if name == "preflight":
            self.recheck()
        self._update_buttons()

    def go_next(self) -> None:
        if self.next_button.isEnabled():
            self.show_page(PAGES[self.stack.currentIndex() + 1])

    def go_back(self) -> None:
        if self.stack.currentIndex() > 0:
            self.show_page(PAGES[self.stack.currentIndex() - 1])

    def _update_buttons(self) -> None:
        i = self.stack.currentIndex()
        page = PAGES[i]
        can_next = i < len(PAGES) - 1
        if page == "safety":
            can_next = can_next and self.ack_given()
        elif page == "preflight":
            can_next = can_next and self.prepared is not None and not self.blocking_issues()
        self.next_button.setEnabled(can_next and not self._checking)
        self.next_button.setVisible(i < len(PAGES) - 1)
        self.back_button.setEnabled(i > 0 and not self._busy)
        self.start_button.setEnabled(self.can_start())
        self.frame_button.setEnabled(self.can_start())
        self.recheck_button.setEnabled(not self._checking)
        self.preview_button.setEnabled(self.prepared is not None)

    # ------------------------------------------------------------------------------- preflight
    def recheck(self) -> None:
        """Plan and run preflight on a worker, then list every issue."""
        if self._checking:
            return
        self._checking = True
        self.prepared = None
        self.preflight_summary.setText("Checking...")
        self.issue_list.clear()
        doc, assets = self.document_source()
        self._update_buttons()

        def done(prepared: PreparedJob) -> None:
            self._checking = False
            self.prepared = prepared
            self._show_issues(prepared)
            self._update_buttons()
            self.checked.emit()

        def failed(exc: BaseException) -> None:
            self._checking = False
            self.preflight_summary.setText(f"Cannot check the job: {exc}")
            self._update_buttons()
            self.checked.emit()

        self.bg.submit(lambda: self.jobs.prepare(doc, assets, JobOptions()), done, failed)

    def _show_issues(self, prepared: PreparedJob) -> None:
        self.issue_list.clear()
        for issue in prepared.issues:
            self.issue_list.addItem(issue_text(issue))
        blocks = len(self.blocking_issues())
        if blocks:
            self.preflight_summary.setText(f"{blocks} blocking issue(s): fix them and check again.")
        elif prepared.issues:
            self.preflight_summary.setText("No blocking issues; review the warnings.")
        else:
            self.preflight_summary.setText("Preflight passed: no issues.")

    def open_preview(self) -> None:
        prepared = self.prepared
        if prepared is None:
            return
        machine = self.jobs.machine
        win = PreviewWindow(Rect(0.0, 0.0, machine.bed_w_mm, machine.bed_h_mm), self.bg, self)
        self.preview = win
        rot = prepared.doc.rotary
        y_scale = rot.y_scale if rot is not None and rot.enabled else 1.0
        lines = emit_lines(prepared.plan, machine)
        win.load_lines(lines, y_scale=y_scale, s_max=machine.s_max)
        win.show()

    # ------------------------------------------------------------------------------- run
    def _run(self, work: Callable[[], object], ok: Callable[[object], None], what: str) -> None:
        self._busy = True
        self.result_label.setText(f"{what}...")
        self._update_buttons()

        def fine(result: object) -> None:
            self._busy = False
            ok(result)
            self._update_buttons()

        def failed(exc: BaseException) -> None:
            self._busy = False
            self.result_label.setText(f"{what} failed: {exc}")
            self._update_buttons()

        self.bg.submit(work, fine, failed)

    def frame(self) -> None:
        if not self.can_start():
            return
        doc, assets = self.document_source()
        self._run(
            lambda: self.jobs.frame(doc, assets, JobOptions(), confirm_safety=True),
            lambda _r: self.result_label.setText("Framing: watch the outline, then press Start."),
            "Frame",
        )

    def start(self) -> None:
        if not self.can_start():
            return
        doc, assets = self.document_source()

        def ok(result: object) -> None:
            assert isinstance(result, RunningJob)
            self._did_start = True
            self.started.emit(result)
            self.accept()

        self._run(
            lambda: self.jobs.start(doc, assets, JobOptions(), confirm_safety=True), ok, "Start"
        )

    def done(self, result: int) -> None:
        if not self._did_start:
            self.jobs.controller.set_safety_ack(False)
        super().done(result)
