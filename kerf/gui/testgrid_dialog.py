"""Material test grid and line-interval test dialogs.

The dialogs only collect parameters. The documents come from ``kerf.app.workflows``
(``make_testgrid``, ``make_interval_test``), and the layers and shapes are added to the current
document through ``DocumentEditor`` as one undo step. Nothing here starts a job: burn the result
through the normal job wizard.
"""

from __future__ import annotations

from PySide6.QtWidgets import (
    QDialog,
    QDoubleSpinBox,
    QFormLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from kerf.app.workflows import (
    make_interval_test,
    make_testgrid,
    merge_generated,
    parse_range,
)
from kerf.core.document import Document
from kerf.core.errors import KerfError
from kerf.gui.undo import DocumentEditor


class _GeneratorDialog(QDialog):
    title = ""
    undo_text = ""

    def __init__(self, editor: DocumentEditor, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWindowTitle(self.title)
        self.editor = editor
        self.form = QFormLayout()
        self.cell_spin = self._spin("cell_size", 0.5, 200.0, 10.0, " mm", 1)
        self.gap_spin = self._spin("gap", 0.0, 100.0, 3.0, " mm", 1)
        self.status_label = QLabel("")
        self.status_label.setObjectName("generator_status")
        self.status_label.setWordWrap(True)
        self.add_button = QPushButton("Add to document")
        self.add_button.setObjectName("generator_add")
        self.add_button.clicked.connect(lambda _c=False: self.add())
        self._fields()
        root = QVBoxLayout(self)
        root.addLayout(self.form)
        root.addWidget(self.status_label)
        root.addWidget(self.add_button)

    def _spin(
        self, name: str, lo: float, hi: float, value: float, suffix: str, decimals: int
    ) -> QDoubleSpinBox:
        box = QDoubleSpinBox()
        box.setObjectName(name)
        box.setRange(lo, hi)
        box.setDecimals(decimals)
        box.setSuffix(suffix)
        box.setValue(value)
        return box

    def _line(self, name: str, text: str) -> QLineEdit:
        edit = QLineEdit(text)
        edit.setObjectName(name)
        return edit

    def _fields(self) -> None:
        raise NotImplementedError

    def generate(self) -> Document:
        raise NotImplementedError

    def add(self) -> bool:
        """Generate and add as one undo step. Errors show in the dialog; nothing is changed."""
        try:
            generated = self.generate()
            layers, shapes = merge_generated(self.editor.service.document, generated)
            self.editor.add_layers_and_shapes(layers, shapes, self.undo_text)
        except (KerfError, ValueError) as exc:
            self.status_label.setText(str(exc))
            return False
        self.status_label.setText(f"Added {len(shapes)} shapes on {len(layers)} layers.")
        return True


class TestGridDialog(_GeneratorDialog):
    __test__ = False  # not a pytest class
    title = "Material test grid"
    undo_text = "Material test grid"

    def _fields(self) -> None:
        self.powers_edit = self._line("grid_powers", "10:100:30")
        self.speeds_edit = self._line("grid_speeds", "1000:5000:2000")
        self.interval_spin = self._spin("grid_interval", 0.01, 5.0, 0.1, " mm", 2)
        self.form.addRow("Power % (MIN:MAX:STEP)", self.powers_edit)
        self.form.addRow("Speed mm/min (MIN:MAX:STEP)", self.speeds_edit)
        self.form.addRow("Cell size", self.cell_spin)
        self.form.addRow("Gap", self.gap_spin)
        self.form.addRow("Line interval", self.interval_spin)

    def generate(self) -> Document:
        return make_testgrid(
            parse_range(self.powers_edit.text()),
            parse_range(self.speeds_edit.text()),
            self.cell_spin.value(),
            self.gap_spin.value(),
            interval_mm=self.interval_spin.value(),
        )


class IntervalTestDialog(_GeneratorDialog):
    title = "Line interval test"
    undo_text = "Line interval test"

    def _fields(self) -> None:
        self.intervals_edit = self._line("interval_range", "0.05:0.2:0.05")
        self.speed_spin = self._spin("interval_speed", 1.0, 60000.0, 3000.0, " mm/min", 0)
        self.power_spin = self._spin("interval_power", 0.0, 100.0, 30.0, " %", 1)
        self.form.addRow("Intervals mm (MIN:MAX:STEP)", self.intervals_edit)
        self.form.addRow("Speed", self.speed_spin)
        self.form.addRow("Power", self.power_spin)
        self.form.addRow("Cell size", self.cell_spin)
        self.form.addRow("Gap", self.gap_spin)

    def generate(self) -> Document:
        return make_interval_test(
            parse_range(self.intervals_edit.text()),
            self.speed_spin.value(),
            self.power_spin.value(),
            self.cell_spin.value(),
            self.gap_spin.value(),
        )
