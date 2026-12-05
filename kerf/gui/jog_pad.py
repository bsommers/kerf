"""Jog pad: four arrow buttons and a step picker; the step is shown in the display unit.

Arrow keys jog while the pad has focus (Shift x10, Alt x0.1, PgUp/PgDn change the step; A24).
``set_y_label("rotate")`` relabels the Y buttons for a rotary setup (Task 20).
"""

from __future__ import annotations

from collections.abc import Sequence

from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QKeyEvent
from PySide6.QtWidgets import QComboBox, QGridLayout, QLabel, QPushButton, QWidget

from kerf.core.units import Unit, format_length


class JogPad(QWidget):
    jog = Signal(float, float)  # dx, dy in mm

    def __init__(
        self, steps_mm: Sequence[float], unit: Unit, parent: QWidget | None = None
    ) -> None:
        super().__init__(parent)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self._unit = unit
        self._y_label = "Y"
        self.step_box = QComboBox()
        self.step_box.setObjectName("jog_step")
        for s in steps_mm:
            self.step_box.addItem("", float(s))
        self.step_box.setCurrentIndex(min(1, self.step_box.count() - 1))
        self.buttons: dict[str, QPushButton] = {}
        grid = QGridLayout(self)
        for name, r, c in (("up", 0, 1), ("left", 1, 0), ("right", 1, 2), ("down", 2, 1)):
            b = QPushButton()
            b.setObjectName(f"jog_{name}")
            b.setFocusPolicy(Qt.FocusPolicy.NoFocus)
            b.clicked.connect(lambda _c=False, n=name: self.jog_dir(n))
            self.buttons[name] = b
            grid.addWidget(b, r, c)
        grid.addWidget(QLabel("Step"), 3, 0)
        grid.addWidget(self.step_box, 3, 1, 1, 2)
        self._relabel()

    # -- labels --------------------------------------------------------------------------------
    @property
    def y_label(self) -> str:
        return self._y_label

    def set_y_label(self, label: str) -> None:
        """Hook for the rotary setup: the Y axis turns the object ("rotate")."""
        self._y_label = label
        self._relabel()

    def set_unit(self, unit: Unit) -> None:
        self._unit = unit
        self._relabel()

    def _relabel(self) -> None:
        y = self._y_label
        for name, text in (("up", f"{y}+"), ("down", f"{y}-"), ("left", "X-"), ("right", "X+")):
            self.buttons[name].setText(text)
        for i in range(self.step_box.count()):
            mm = float(self.step_box.itemData(i))
            self.step_box.setItemText(i, format_length(mm, self._unit))

    # -- jogging -------------------------------------------------------------------------------
    def step_mm(self) -> float:
        data = self.step_box.currentData()
        return float(data) if data is not None else 1.0

    def jog_dir(self, name: str, scale: float = 1.0) -> None:
        d = self.step_mm() * scale
        dx, dy = {"up": (0.0, d), "down": (0.0, -d), "left": (-d, 0.0), "right": (d, 0.0)}[name]
        self.jog.emit(dx, dy)

    def keyPressEvent(self, ev: QKeyEvent) -> None:  # noqa: N802
        keys = {
            Qt.Key.Key_Up: "up",
            Qt.Key.Key_Down: "down",
            Qt.Key.Key_Left: "left",
            Qt.Key.Key_Right: "right",
        }
        key = Qt.Key(ev.key())
        mods = ev.modifiers()
        if key in keys:
            scale = 1.0
            if mods & Qt.KeyboardModifier.ShiftModifier:
                scale = 10.0
            elif mods & Qt.KeyboardModifier.AltModifier:
                scale = 0.1
            self.jog_dir(keys[key], scale)
        elif key in (Qt.Key.Key_PageUp, Qt.Key.Key_PageDown):
            step = 1 if key == Qt.Key.Key_PageUp else -1
            i = min(max(self.step_box.currentIndex() + step, 0), self.step_box.count() - 1)
            self.step_box.setCurrentIndex(i)
        else:
            super().keyPressEvent(ev)
            return
        ev.accept()
