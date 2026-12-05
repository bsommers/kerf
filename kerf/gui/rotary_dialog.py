"""Rotary (R3) setup dialog: document rotary settings and the y-scale calibration wizard.

Choosing the R3 hardware pre-fills steps per revolution and roller diameter from the machine
profile; the object diameter shows the circumference (the canvas wrap height). Calibration burns
``rotary_test_doc`` through the job wizard (so the safety acknowledgement, preflight and
``JobService.start`` all apply), then the measured length is turned into a new ``y_scale``.
All the arithmetic lives in ``kerf.app.workflows``; this module only holds widgets.
"""

from __future__ import annotations

import math
from collections.abc import Callable

from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialog,
    QDoubleSpinBox,
    QFormLayout,
    QGroupBox,
    QLabel,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from kerf.app.services import JobService, RunningJob
from kerf.app.workflows import (
    CALIBRATION_LENGTH_MM,
    DEFAULT_OBJECT_DIAMETER_MM,
    WorkflowError,
    apply_calibration,
    calibration_document,
    rotary_from_hardware,
    y_steps_per_mm,
)
from kerf.core.assets import AssetStore
from kerf.core.document import Document, RotarySettings
from kerf.core.machine import MachineProfile
from kerf.gui.controller_bridge import BackgroundCalls
from kerf.gui.job_wizard import DocumentSource, JobWizard
from kerf.gui.undo import DocumentEditor
from kerf.plan.rotary import initial_y_scale

NO_MACHINE_TEXT = "Connect to the machine first: the calibration burn goes through the job wizard."


def _spin(maximum: float, decimals: int, suffix: str) -> QDoubleSpinBox:
    box = QDoubleSpinBox()
    box.setRange(0.0, maximum)
    box.setDecimals(decimals)
    box.setSuffix(suffix)
    return box


class RotaryDialog(QDialog):
    def __init__(
        self,
        machine: MachineProfile,
        editor: DocumentEditor,
        job_service: Callable[[], JobService | None],
        bg: BackgroundCalls | None = None,
        parent: QWidget | None = None,
        track_job: Callable[[RunningJob], None] | None = None,
    ) -> None:
        super().__init__(parent)
        self.setWindowTitle("Rotary setup")
        self.track_job = track_job
        self.machine = machine
        self.editor = editor
        self.job_service = job_service
        self.bg = bg
        self.wizard: JobWizard | None = None
        self._build()
        self.load()

    # ------------------------------------------------------------------------------ layout
    @property
    def document(self) -> Document:
        return self.editor.service.document

    def _build(self) -> None:
        self.enabled_box = QCheckBox("Use the rotary for this document")
        self.enabled_box.setObjectName("rotary_enabled")
        self.hardware_box = QComboBox()
        self.hardware_box.setObjectName("rotary_hardware")
        for hw in self.machine.rotaries:
            self.hardware_box.addItem(hw.name, hw.id)
        self.steps_spin = _spin(1_000_000, 0, " steps/rev")
        self.steps_spin.setObjectName("rotary_steps")
        self.roller_spin = _spin(500, 2, " mm")
        self.roller_spin.setObjectName("rotary_roller")
        self.object_spin = _spin(2000, 2, " mm")
        self.object_spin.setObjectName("rotary_object")
        self.circ_label = QLabel("")
        self.circ_label.setObjectName("rotary_circumference")
        self.scale_label = QLabel("")
        self.scale_label.setObjectName("rotary_y_scale")
        self.invert_box = QCheckBox("Invert rotation direction")
        self.invert_box.setObjectName("rotary_invert")
        self.status_label = QLabel("")
        self.status_label.setObjectName("rotary_status")
        self.status_label.setWordWrap(True)
        self.apply_button = QPushButton("Apply")
        self.apply_button.setObjectName("rotary_apply")

        form = QFormLayout()
        form.addRow(self.enabled_box)
        form.addRow("Rotary hardware", self.hardware_box)
        form.addRow("Steps per revolution", self.steps_spin)
        form.addRow("Roller diameter", self.roller_spin)
        form.addRow("Object diameter", self.object_spin)
        form.addRow("Circumference (wrap height)", self.circ_label)
        form.addRow("Y scale", self.scale_label)
        form.addRow(self.invert_box)

        self.length_spin = _spin(500, 1, " mm")
        self.length_spin.setValue(CALIBRATION_LENGTH_MM)
        self.length_spin.setObjectName("rotary_cal_length")
        self.burn_button = QPushButton("Burn test line...")
        self.burn_button.setObjectName("rotary_burn")
        self.measured_spin = _spin(5000, 2, " mm")
        self.measured_spin.setObjectName("rotary_measured")
        self.store_button = QPushButton("Store calibration")
        self.store_button.setObjectName("rotary_store")
        self.cal_result = QLabel("")
        self.cal_result.setObjectName("rotary_cal_result")
        self.cal_result.setWordWrap(True)
        cal = QGroupBox("Calibration")
        cal_form = QFormLayout(cal)
        cal_form.addRow(
            QLabel(
                "Burn the test line on the object, measure its length along the surface "
                "with a flexible ruler, then enter it."
            )
        )
        cal_form.addRow("Test line length", self.length_spin)
        cal_form.addRow(self.burn_button)
        cal_form.addRow("Measured length", self.measured_spin)
        cal_form.addRow(self.store_button)
        cal_form.addRow(self.cal_result)

        root = QVBoxLayout(self)
        root.addLayout(form)
        root.addWidget(self.status_label)
        root.addWidget(self.apply_button)
        root.addWidget(cal)

        self.hardware_box.currentIndexChanged.connect(lambda _i: self.choose_hardware())
        self.steps_spin.valueChanged.connect(lambda _v: self._refresh_labels())
        self.roller_spin.valueChanged.connect(lambda _v: self._refresh_labels())
        self.object_spin.valueChanged.connect(lambda _v: self._refresh_labels())
        self.apply_button.clicked.connect(lambda _c=False: self.apply())
        self.burn_button.clicked.connect(lambda _c=False: self.open_burn_wizard())
        self.store_button.clicked.connect(lambda _c=False: self.store_calibration())

    # ------------------------------------------------------------------------------ state
    def load(self) -> None:
        """Fill the widgets from the document (or the machine's first rotary when it has none)."""
        rot = self.document.rotary
        if rot is None:
            self.enabled_box.setChecked(False)
            self.object_spin.setValue(DEFAULT_OBJECT_DIAMETER_MM)
            self.invert_box.setChecked(False)
            self.choose_hardware()
        else:
            self.enabled_box.setChecked(rot.enabled)
            self.steps_spin.setValue(rot.steps_per_rev)
            self.roller_spin.setValue(rot.roller_diameter_mm)
            self.object_spin.setValue(rot.object_diameter_mm)
            self.invert_box.setChecked(rot.y_invert)
        self._refresh_labels()

    def choose_hardware(self) -> None:
        """Pre-fill steps and roller from the chosen hardware entry."""
        idx = self.hardware_box.currentIndex()
        if idx < 0:
            return
        hw = self.machine.rotaries[idx]
        self.steps_spin.setValue(hw.steps_per_rev)
        self.roller_spin.setValue(hw.roller_diameter_mm)

    def _form_settings(self) -> RotarySettings:
        """Settings from the widgets; keeps the calibration while the geometry is unchanged."""
        steps = self.steps_spin.value()
        roller = self.roller_spin.value()
        obj = self.object_spin.value()
        cur = self.document.rotary
        if not self.machine.rotaries:
            raise WorkflowError("this machine profile has no rotary hardware")
        base = rotary_from_hardware(
            self.machine,
            self.machine.rotaries[max(self.hardware_box.currentIndex(), 0)],
            obj,
            enabled=self.enabled_box.isChecked(),
            y_invert=self.invert_box.isChecked(),
        )
        y_scale = initial_y_scale(steps, roller, y_steps_per_mm(self.machine))
        calibrated = False
        if cur is not None and cur.steps_per_rev == steps and cur.roller_diameter_mm == roller:
            y_scale, calibrated = cur.y_scale, cur.calibrated
        return base.model_copy(
            update={
                "steps_per_rev": steps,
                "roller_diameter_mm": roller,
                "y_scale": y_scale,
                "calibrated": calibrated,
            }
        )

    def _refresh_labels(self) -> None:
        obj = self.object_spin.value()
        rot = self.document.rotary
        if obj > 0:
            self.circ_label.setText(f"{math.pi * obj:.1f} mm")
        else:
            self.circ_label.setText("-")
        if rot is None:
            self.scale_label.setText("not set")
            self.status_label.setText("Rotary is off for this document.")
            return
        state = "calibrated" if rot.calibrated else "NOT calibrated (default from the roller)"
        self.scale_label.setText(f"{rot.y_scale:.4f} ({state})")
        self.status_label.setText(
            ("Rotary is on. " if rot.enabled else "Rotary is off. ")
            + ("" if rot.calibrated else "Run the calibration before an important job.")
        )

    def apply(self) -> bool:
        """Write the widgets to the document as one undo step."""
        try:
            rot = self._form_settings()
        except (WorkflowError, ValueError) as exc:
            self.status_label.setText(f"Cannot apply: {exc}")
            return False
        if not self.enabled_box.isChecked() and self.document.rotary is None:
            self._refresh_labels()
            return True
        self.editor.set_rotary(rot)
        self._refresh_labels()
        return True

    # ------------------------------------------------------------------------------ calibration
    def open_burn_wizard(self) -> JobWizard | None:
        """Burn the test line through the job wizard (ack, preflight, ``JobService.start``)."""
        jobs = self.job_service()
        if jobs is None:
            self.cal_result.setText(NO_MACHINE_TEXT)
            return None
        if not self.enabled_box.isChecked():
            self.enabled_box.setChecked(True)
        if not self.apply():
            return None
        rot = self.document.rotary
        assert rot is not None
        length = self.length_spin.value()
        try:
            doc = calibration_document(rot, length)
        except WorkflowError as exc:
            self.cal_result.setText(str(exc))
            return None
        source: DocumentSource = lambda: (doc, AssetStore())  # noqa: E731
        wiz = JobWizard(jobs, source, self.bg, self)
        self.wizard = wiz
        if self.track_job is not None:
            wiz.started.connect(self.track_job)
        wiz.started.connect(
            lambda _r: self.cal_result.setText(
                "Burning the test line. When it finishes, measure it and enter the length."
            )
        )
        wiz.open()
        return wiz

    def store_calibration(self) -> bool:
        rot = self.document.rotary
        if rot is None:
            self.cal_result.setText("Apply the rotary settings first.")
            return False
        try:
            new = apply_calibration(rot, self.measured_spin.value(), self.length_spin.value())
        except WorkflowError as exc:
            self.cal_result.setText(str(exc))
            return False
        self.editor.set_rotary(new, "Rotary calibration")
        self.cal_result.setText(f"Stored y scale {new.y_scale:.4f}; rotary is now calibrated.")
        self._refresh_labels()
        return True
