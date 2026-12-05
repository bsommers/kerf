"""Registration dialog: line a design up with material placed on the bed.

For each of N design points (snapped to shape vertices): jog the head to the matching feature
(the fire pointer is optional and goes through the machine panel's hold-to-fire, which asks for
the safety acknowledgement) and capture the current position, or click the feature in the camera
picture. Then solve, read the residual, and apply the fit to ``job.registration``.
"""

from __future__ import annotations

from PySide6.QtCore import QPointF, Qt
from PySide6.QtGui import QMouseEvent
from PySide6.QtWidgets import (
    QComboBox,
    QDialog,
    QDoubleSpinBox,
    QHBoxLayout,
    QLabel,
    QListWidget,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from kerf.app.camera_service import CameraService
from kerf.app.registration_flow import (
    RegistrationDraft,
    clear_registration,
    pixel_to_bed,
    shape_vertices,
    snap_to_vertex,
)
from kerf.app.services import DocumentService
from kerf.core.errors import KerfError
from kerf.core.geometry import Pt
from kerf.gui.camera_wizard import ClickImage
from kerf.gui.canvas import CanvasView
from kerf.gui.jog_pad import JogPad
from kerf.gui.machine_panel import MachinePanel
from kerf.gui.undo import DocumentEditor
from kerf.registration.fit import RegistrationError

MODES: tuple[tuple[str, str | None], ...] = (
    ("Automatic", None),
    ("Translate only", "translate"),
    ("Rotate and translate", "rigid"),
    ("Rotate, translate and scale", "similarity"),
)
COORD_RANGE_MM = 100000.0


class _PickTool:
    """Canvas tool: a left click picks a design point (snapped to the nearest vertex)."""

    def __init__(self, on_pick: object) -> None:
        self._on_pick = on_pick

    def press(self, pos: QPointF, event: QMouseEvent) -> bool:
        if event.button() != Qt.MouseButton.LeftButton:
            return False
        self._on_pick(Pt(pos.x(), pos.y()))  # type: ignore[operator]
        return True

    def move(self, pos: QPointF, event: QMouseEvent) -> bool:
        return False

    def release(self, pos: QPointF, event: QMouseEvent) -> bool:
        return False

    def double_click(self, pos: QPointF, event: QMouseEvent) -> bool:
        return False

    def key(self, event: object) -> bool:
        return False


class RegistrationDialog(QDialog):
    def __init__(
        self,
        service: DocumentService,
        editor: DocumentEditor,
        panel: MachinePanel,
        camera: CameraService | None = None,
        view: CanvasView | None = None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.setWindowTitle("Registration")
        self.setModal(False)
        self.service = service
        self.editor = editor
        self.panel = panel
        self.camera = camera
        self.view = view
        self.draft = RegistrationDraft()
        self._prev_tool: object = None
        self._frame_size: tuple[int, int] | None = None

        self.design_x = self._spin("reg_design_x")
        self.design_y = self._spin("reg_design_y")
        self.snap_button = self._button("reg_snap", "Snap to vertex", self.snap_design)
        self.pick_button = self._button("reg_pick", "Pick on canvas", self.start_pick)
        self.jog_pad = JogPad(
            [
                float(panel.jog_pad.step_box.itemData(i))
                for i in range(panel.jog_pad.step_box.count())
            ],
            panel.signals.unit,
        )
        self.jog_pad.jog.connect(panel.jog)
        self.fire_button = QPushButton("Hold to fire pointer")
        self.fire_button.setObjectName("reg_fire")
        self.fire_button.pressed.connect(panel.begin_fire)
        self.fire_button.released.connect(panel.end_fire)
        self.capture_button = self._button(
            "reg_capture", "Capture current position", self.capture_position
        )
        self.image = ClickImage()
        self.image.setObjectName("reg_image")
        self.image.clicked.connect(lambda p: self.capture_pixel(Pt(p.x(), p.y())))
        self.frame_button = self._button("reg_frame", "Show camera frame", self.show_frame)
        self.points = QListWidget()
        self.points.setObjectName("reg_points")
        self.remove_button = self._button("reg_remove", "Remove last", self.remove_last)
        self.mode_box = QComboBox()
        self.mode_box.setObjectName("reg_mode")
        for text, value in MODES:
            self.mode_box.addItem(text, value)
        self.solve_button = self._button("reg_solve", "Solve", self.solve)
        self.apply_button = self._button("reg_apply", "Apply to job", self.apply)
        self.clear_button = self._button("reg_clear", "Clear registration", self.clear_job)
        self.report = QLabel("")
        self.report.setObjectName("reg_result")
        self.report.setWordWrap(True)
        self.apply_button.setEnabled(False)

        lay = QVBoxLayout(self)
        lay.addWidget(
            QLabel(
                "1. Choose a design point (snaps to shape vertices).  2. Jog to the matching "
                "feature on the material, or click it in the camera picture.  3. Capture.  "
                "Repeat, then solve and apply."
            )
        )
        row = QHBoxLayout()
        for w in (
            QLabel("Design X"),
            self.design_x,
            QLabel("Y"),
            self.design_y,
            self.snap_button,
            self.pick_button,
        ):
            row.addWidget(w)
        lay.addLayout(row)
        row2 = QHBoxLayout()
        row2.addWidget(self.jog_pad)
        col = QVBoxLayout()
        col.addWidget(self.fire_button)
        col.addWidget(self.capture_button)
        row2.addLayout(col)
        lay.addLayout(row2)
        lay.addWidget(self.frame_button)
        lay.addWidget(self.image)
        lay.addWidget(self.points)
        row3 = QHBoxLayout()
        row3_widgets: list[QWidget] = [
            self.remove_button,
            self.mode_box,
            self.solve_button,
            self.apply_button,
            self.clear_button,
        ]
        for w3 in row3_widgets:
            row3.addWidget(w3)
        lay.addLayout(row3)
        lay.addWidget(self.report)

    # ------------------------------------------------------------------ builders
    @staticmethod
    def _spin(name: str) -> QDoubleSpinBox:
        sp = QDoubleSpinBox()
        sp.setObjectName(name)
        sp.setRange(-COORD_RANGE_MM, COORD_RANGE_MM)
        sp.setDecimals(3)
        sp.setSuffix(" mm")
        return sp

    @staticmethod
    def _button(name: str, text: str, slot: object) -> QPushButton:
        b = QPushButton(text)
        b.setObjectName(name)
        b.clicked.connect(lambda _c=False: slot())  # type: ignore[operator]
        return b

    # ------------------------------------------------------------------ design point
    def design_point(self) -> Pt:
        return Pt(self.design_x.value(), self.design_y.value())

    def set_design_point(self, pt: Pt) -> None:
        self.design_x.setValue(pt.x)
        self.design_y.setValue(pt.y)

    def snap_design(self) -> bool:
        snapped, hit = snap_to_vertex(
            self.design_point(), shape_vertices(self.service.document.shapes)
        )
        self.set_design_point(snapped)
        if not hit:
            self.report.setText("No shape vertex nearby; using the typed position.")
        return hit

    def start_pick(self) -> None:
        if self.view is None:
            return
        self._prev_tool = self.view.tool
        self.view.tool = _PickTool(self._picked)
        self.report.setText("Click a point on the canvas.")

    def _picked(self, pt: Pt) -> None:
        self.stop_pick()
        self.set_design_point(pt)
        self.snap_design()

    def stop_pick(self) -> None:
        if self.view is not None and isinstance(self.view.tool, _PickTool):
            self.view.tool = self._prev_tool  # type: ignore[assignment]

    # ------------------------------------------------------------------ capture
    def capture_position(self) -> bool:
        """Pair the design point with the machine's current work position."""
        jobs = self.panel.jobs
        if jobs is None:
            self.report.setText("Connect to the machine first.")
            return False
        wpos = jobs.wpos()
        if wpos is None:
            self.report.setText("The machine position is not known yet; try again.")
            return False
        return self._add(wpos, jobs.session.log.wco)

    def show_frame(self) -> bool:
        frame = self.camera.latest_frame() if self.camera is not None else None
        if frame is None:
            self.report.setText("No camera frame; start the camera first.")
            return False
        self._frame_size = (int(frame.shape[1]), int(frame.shape[0]))
        self.image.set_frame(frame)
        return True

    def capture_pixel(self, px: Pt) -> bool:
        """Pair the design point with a clicked camera pixel mapped to bed mm."""
        if self.camera is None:
            self.report.setText("No camera available.")
            return False
        try:
            bed = pixel_to_bed(
                self.camera.calibration(),
                self.camera.setup_name,
                px,
                self._frame_size,
            )
        except KerfError as exc:
            self.report.setText(str(exc))
            return False
        return self._add(bed, None)

    def _add(self, machine: Pt, wco: Pt | None) -> bool:
        try:
            self.draft.add(self.design_point(), machine, wco)
        except RegistrationError as exc:
            self.report.setText(str(exc))
            return False
        d = self.draft.design[-1]
        self.points.addItem(
            f"{len(self.draft)}: design ({d.x:.3f}, {d.y:.3f}) "
            f"-> machine ({machine.x:.3f}, {machine.y:.3f})"
        )
        self.apply_button.setEnabled(False)
        self.report.setText(f"Captured {len(self.draft)} point(s).")
        return True

    def remove_last(self) -> None:
        if len(self.draft):
            self.draft.remove_last()
            self.points.takeItem(self.points.count() - 1)
            self.apply_button.setEnabled(False)

    # ------------------------------------------------------------------ solve / apply
    def solve(self) -> bool:
        try:
            fit = self.draft.solve(self.mode_box.currentData())
        except RegistrationError as exc:
            self.apply_button.setEnabled(False)
            self.report.setText(f"Cannot solve: {exc}")
            return False
        self.apply_button.setEnabled(True)
        self.report.setText(
            f"{fit.mode} fit: residual rms {fit.residual_rms_mm:.3f} mm, "
            f"worst {fit.max_err_mm:.3f} mm."
        )
        return True

    def apply(self) -> bool:
        try:
            doc = self.draft.apply(self.service.document)
        except RegistrationError as exc:
            self.report.setText(str(exc))
            return False
        self.editor.replace_document(doc, "Apply registration")
        self.report.setText(self.report.text() + " Applied to the job.")
        return True

    def clear_job(self) -> None:
        self.editor.replace_document(
            clear_registration(self.service.document), "Clear registration"
        )
        self.report.setText("Registration cleared; the job uses its normal origin.")

    def done(self, result: int) -> None:
        self.stop_pick()
        self.panel.end_fire()
        super().done(result)
