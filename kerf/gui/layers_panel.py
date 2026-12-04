"""The Layers dock: add, edit and reorder layers; apply or save presets and material recipes.

Layer order is output order. Every change is a ``DocumentEditor.set_layers`` call (one undo
step); a value the model rejects reverts the field.
"""

from __future__ import annotations

from collections.abc import Callable

from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QColor, QIcon, QPixmap
from PySide6.QtWidgets import (
    QCheckBox,
    QColorDialog,
    QComboBox,
    QDoubleSpinBox,
    QFormLayout,
    QHBoxLayout,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QPushButton,
    QSpinBox,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from kerf.app import edit_ops as ops
from kerf.app.context import AppContext
from kerf.app.services import DocumentService
from kerf.core.document import CutSettings, Layer
from kerf.core.errors import KerfError
from kerf.gui.preset_menu import PresetActions, PresetMenu
from kerf.gui.signals import GuiSignals
from kerf.gui.undo import DocumentEditor
from kerf.materials.db import RecipeRow

MODES = ("line", "fill", "image")


def _swatch(color: str) -> QIcon:
    pm = QPixmap(14, 14)
    pm.fill(QColor(color))
    return QIcon(pm)


class LayersPanel(QWidget):
    active_layer_changed = Signal(str)

    def __init__(
        self,
        ctx: AppContext,
        service: DocumentService,
        editor: DocumentEditor,
        signals: GuiSignals,
        guard: Callable[[Callable[[], None]], None] | None = None,
        open_materials: Callable[[], None] | None = None,
    ) -> None:
        super().__init__()
        self.ctx, self.service, self.editor = ctx, service, editor
        self._guard = guard or (lambda fn: fn())
        self._building = False
        self.list = QListWidget()
        self.list.setObjectName("layer_list")
        self.add_btn = QPushButton("Add")
        self.remove_btn = QPushButton("Remove")
        self.up_btn = QPushButton("Up")
        self.down_btn = QPushButton("Down")
        self.name_edit = QLineEdit()
        self.mode_box = QComboBox()
        self.mode_box.addItems(MODES)
        self.output_box = QCheckBox("Output")
        self.color_btn = QPushButton("Colour...")
        self.speed = self._spin(1, 60000, 0, " mm/min")
        self.power_max = self._spin(0, 100, 1, " %")
        self.power_min = self._spin(0, 100, 1, " %")
        self.passes = QSpinBox()
        self.passes.setRange(1, 100)
        self.air = QCheckBox("Air assist")
        self.interval = self._spin(0.01, 5, 3, " mm")
        for w, n in (
            (self.list, "layer_list"),
            (self.name_edit, "layer_name"),
            (self.mode_box, "layer_mode"),
            (self.output_box, "layer_output"),
            (self.color_btn, "layer_color"),
            (self.speed, "layer_speed"),
            (self.power_max, "layer_power_max"),
            (self.power_min, "layer_power_min"),
            (self.passes, "layer_passes"),
            (self.air, "layer_air"),
            (self.interval, "layer_interval"),
            (self.add_btn, "layer_add"),
            (self.remove_btn, "layer_remove"),
            (self.up_btn, "layer_up"),
            (self.down_btn, "layer_down"),
        ):
            w.setObjectName(n)

        self.preset_actions = PresetActions(ctx.config, self)
        self.preset_menu = PresetMenu(
            self.preset_actions, open_materials or (lambda: None), self, guard=self._guard
        )
        self.preset_btn = QToolButton()
        self.preset_btn.setText(self.preset_menu.title() + "...")
        self.preset_btn.setMenu(self.preset_menu)
        self.preset_btn.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
        self.preset_btn.setObjectName("layer_presets")

        buttons = QHBoxLayout()
        for b in (self.add_btn, self.remove_btn, self.up_btn, self.down_btn):
            buttons.addWidget(b)
        form = QFormLayout()
        form.addRow("Name", self.name_edit)
        form.addRow("Mode", self.mode_box)
        form.addRow(self.output_box)
        form.addRow("Colour", self.color_btn)
        form.addRow("Speed", self.speed)
        form.addRow("Power max", self.power_max)
        form.addRow("Power min", self.power_min)
        form.addRow("Passes", self.passes)
        form.addRow("Line interval", self.interval)
        form.addRow(self.air)
        form.addRow(self.preset_btn)
        lay = QVBoxLayout(self)
        lay.addWidget(self.list)
        lay.addLayout(buttons)
        lay.addLayout(form)

        self.list.currentRowChanged.connect(self._on_row)
        self.add_btn.clicked.connect(lambda _c=False: self._guard(self.add_layer))
        self.remove_btn.clicked.connect(lambda _c=False: self._guard(self.remove_current))
        self.up_btn.clicked.connect(lambda _c=False: self.move_current(-1))
        self.down_btn.clicked.connect(lambda _c=False: self.move_current(1))
        self.name_edit.editingFinished.connect(lambda: self._edit(name=self.name_edit.text()))
        self.mode_box.activated.connect(lambda _i: self._edit(mode=self.mode_box.currentText()))
        self.output_box.clicked.connect(lambda on: self._edit(output=on))
        self.color_btn.clicked.connect(lambda _c=False: self._pick_color())
        self.speed.editingFinished.connect(
            lambda: self._edit_settings(speed_mm_min=self.speed.value())
        )
        self.power_max.editingFinished.connect(
            lambda: self._edit_settings(power_max_pct=self.power_max.value())
        )
        self.power_min.editingFinished.connect(
            lambda: self._edit_settings(power_min_pct=self.power_min.value())
        )
        self.passes.editingFinished.connect(lambda: self._edit_settings(passes=self.passes.value()))
        self.air.clicked.connect(lambda on: self._edit_settings(air_assist=on))
        self.interval.editingFinished.connect(
            lambda: self._edit_settings(line_interval_mm=self.interval.value())
        )
        signals.document_changed.connect(lambda _o, _n: self.refresh())
        self.refresh()

    @staticmethod
    def _spin(lo: float, hi: float, decimals: int, suffix: str) -> QDoubleSpinBox:
        s = QDoubleSpinBox()
        s.setRange(lo, hi)
        s.setDecimals(decimals)
        s.setSuffix(suffix)
        s.setKeyboardTracking(False)
        return s

    # ------------------------------------------------------------------ state
    def layers(self) -> list[Layer]:
        return self.service.document.layers

    def current_layer(self) -> Layer | None:
        i = self.list.currentRow()
        layers = self.layers()
        return layers[i] if 0 <= i < len(layers) else None

    def select_layer(self, layer_id: str) -> None:
        for i, la in enumerate(self.layers()):
            if la.id == layer_id:
                self.list.setCurrentRow(i)
                return

    def refresh(self) -> None:
        """Rebuild the list and fields from the document, keeping the current layer."""
        keep = self.current_layer()
        self._building = True
        try:
            self.list.clear()
            for la in self.layers():
                item = QListWidgetItem(_swatch(la.color), f"{la.name}  ({la.mode})")
                item.setData(Qt.ItemDataRole.UserRole, la.id)
                if not la.output:
                    item.setForeground(QColor("#888888"))
                self.list.addItem(item)
            row = 0
            if keep is not None:
                row = next((i for i, la in enumerate(self.layers()) if la.id == keep.id), 0)
            self.list.setCurrentRow(row if self.layers() else -1)
            self._load(self.current_layer())
        finally:
            self._building = False

    def _load(self, la: Layer | None) -> None:
        for w in (
            self.name_edit,
            self.mode_box,
            self.output_box,
            self.speed,
            self.power_max,
            self.power_min,
            self.passes,
            self.air,
            self.interval,
        ):
            w.blockSignals(True)
            w.setEnabled(la is not None)
        self.color_btn.setEnabled(la is not None)
        if la is not None:
            st = la.settings
            self.name_edit.setText(la.name)
            self.mode_box.setCurrentText(la.mode)
            self.output_box.setChecked(la.output)
            self.color_btn.setStyleSheet(f"background: {la.color};")
            self.color_btn.setToolTip(la.color)
            self.speed.setValue(st.speed_mm_min)
            self.power_max.setValue(st.power_max_pct)
            self.power_min.setValue(st.power_min_pct)
            self.passes.setValue(st.passes)
            self.air.setChecked(st.air_assist)
            self.interval.setValue(st.line_interval_mm)
            self.interval.setEnabled(la.mode != "line")
        for w in (
            self.name_edit,
            self.mode_box,
            self.output_box,
            self.speed,
            self.power_max,
            self.power_min,
            self.passes,
            self.air,
            self.interval,
        ):
            w.blockSignals(False)
        self.remove_btn.setEnabled(la is not None and len(self.layers()) > 1)
        self.up_btn.setEnabled(self.list.currentRow() > 0)
        self.down_btn.setEnabled(0 <= self.list.currentRow() < len(self.layers()) - 1)

    def _on_row(self, _row: int) -> None:
        if self._building:
            return
        la = self.current_layer()
        self._load(la)
        if la is not None:
            self.active_layer_changed.emit(la.id)

    # ------------------------------------------------------------------ edits
    def replace_current(self, new: Layer, text: str = "Edit layer") -> None:
        """Commit ``new`` in place of the current layer; a rejected value reverts the fields."""
        try:
            self.editor.set_layers(ops.replace_layer(self.layers(), new), text)
        except ValueError:
            self.refresh()

    def _edit(self, **changes: object) -> None:
        la = self.current_layer()
        if la is None or self._building:
            return
        if all(getattr(la, k) == v for k, v in changes.items()):
            return
        self.replace_current(la.model_copy(update=changes), "Edit layer")

    def _edit_settings(self, **changes: object) -> None:
        la = self.current_layer()
        if la is None or self._building:
            return
        if all(getattr(la.settings, k) == v for k, v in changes.items()):
            return
        try:
            st = CutSettings.model_validate({**la.settings.model_dump(), **changes})
        except ValueError:
            self.refresh()
            return
        self.replace_current(la.model_copy(update={"settings": st}), "Edit layer settings")

    def set_color(self, color: str) -> None:
        self._edit(color=color)

    def _pick_color(self) -> None:
        la = self.current_layer()
        if la is None:
            return
        c = QColorDialog.getColor(QColor(la.color), self, "Layer colour")
        if c.isValid():
            self.set_color(c.name())

    def add_layer(self) -> None:
        new = ops.new_layer(self.layers())
        self.editor.set_layers([*self.layers(), new], "Add layer")
        self.select_layer(new.id)

    def remove_current(self) -> None:
        la = self.current_layer()
        if la is None:
            return
        if any(s.layer_id == la.id for s in self.service.document.shapes):
            raise KerfError(f"layer {la.name!r} still has shapes; move or delete them first")
        if len(self.layers()) <= 1:
            raise KerfError("a document needs at least one layer")
        self.editor.set_layers([x for x in self.layers() if x.id != la.id], "Remove layer")

    def move_current(self, delta: int) -> None:
        la, i = self.current_layer(), self.list.currentRow()
        if la is None:
            return
        moved = ops.move_layer(self.layers(), i, delta)
        if moved != self.layers():
            self.editor.set_layers(moved, "Reorder layers")
            self.select_layer(la.id)

    def apply_recipe(self, row: RecipeRow) -> None:
        la = self.current_layer()
        if la is None:
            raise KerfError("no layer selected")
        self.replace_current(ops.with_recipe(la, row.settings, row.id), "Apply material recipe")
