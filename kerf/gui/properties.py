"""The Properties dock: numeric fields for the selection, shown in the display unit.

Length fields take unit strings ("1in", "3/8 in", "12") through ``parse_length``; a bare
number means the current display unit. Every commit is a ``DocumentEditor`` call, so each
edit is one undo step; a rejected value (bad text, or one the model refuses) reverts the field.
"""

from __future__ import annotations

from collections.abc import Callable
from functools import partial
from uuid import UUID

from PySide6.QtCore import Signal
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDoubleSpinBox,
    QFormLayout,
    QLabel,
    QLineEdit,
    QSpinBox,
    QVBoxLayout,
    QWidget,
)

from kerf.app import edit_ops as ops
from kerf.app.services import DocumentService
from kerf.core.document import (
    EllipseShape,
    ImageShape,
    PolygonShape,
    RectShape,
    Shape,
    TextShape,
)
from kerf.core.errors import UnitParseError
from kerf.core.units import format_length, parse_length
from kerf.gui.canvas import CanvasScene
from kerf.gui.signals import GuiSignals
from kerf.gui.text_tool import retext
from kerf.gui.undo import DocumentEditor
from kerf.qtbridge.fonts import available_families

_EPS = 1e-9


class LengthEdit(QLineEdit):
    """A length in millimetres shown in the display unit; commits parsed unit strings."""

    committed = Signal(float)  # new value in mm

    def __init__(self, signals: GuiSignals) -> None:
        super().__init__()
        self._signals = signals
        self._mm = 0.0
        self.editingFinished.connect(self._on_finished)

    @property
    def value_mm(self) -> float:
        return self._mm

    def set_value_mm(self, mm: float) -> None:
        self._mm = mm
        self.setText(format_length(mm, self._signals.unit))
        self.setStyleSheet("")
        self.setToolTip("")

    def _on_finished(self) -> None:
        text = self.text()
        try:
            mm = parse_length(text, self._signals.unit)
        except UnitParseError as exc:
            self.set_value_mm(self._mm)  # revert
            self.setToolTip(str(exc))
            self.setStyleSheet("background: #5a2a2a;")
            return
        if abs(mm - self._mm) > _EPS:
            self.committed.emit(mm)
        else:
            self.set_value_mm(self._mm)  # re-render, e.g. "1in" shown as the canonical text


class PropertiesPanel(QWidget):
    """Edits the selected shape(s); rebuilt when the selection changes, refreshed on edits."""

    def __init__(
        self,
        scene: CanvasScene,
        service: DocumentService,
        editor: DocumentEditor,
        signals: GuiSignals,
    ) -> None:
        super().__init__()
        self.scene, self.service, self.editor, self.signals = scene, service, editor, signals
        self._ids: tuple[UUID, ...] = ()
        self._loaders: list[Callable[[Shape], None]] = []
        self.fields: dict[str, QWidget] = {}
        self._outer = QVBoxLayout(self)
        self._empty = QLabel("Select a shape to edit its properties.")
        self._outer.addWidget(self._empty)
        self._form_widget: QWidget | None = None
        self._outer.addStretch(1)
        scene.selectionChanged.connect(self._on_selection)
        signals.document_changed.connect(lambda _o, _n: self.refresh())
        signals.unit_changed.connect(lambda _u: self.refresh())
        self._on_selection()

    # ------------------------------------------------------------------ selection
    def selected(self) -> list[Shape]:
        ids = self.scene.selected_ids()
        return [s for s in self.service.document.shapes if s.id in ids]

    def _on_selection(self) -> None:
        shapes = self.selected()
        ids = tuple(s.id for s in shapes)
        if ids != self._ids:
            self._ids = ids
            self._rebuild(shapes)
        else:
            self.refresh()

    def _rebuild(self, shapes: list[Shape]) -> None:
        if self._form_widget is not None:
            self._form_widget.setParent(None)
            self._form_widget.deleteLater()
            self._form_widget = None
        self._loaders = []
        self.fields = {}
        self._empty.setVisible(not shapes)
        if not shapes:
            return
        body = QWidget()
        form = QFormLayout(body)
        self._form_widget = body
        self._outer.insertWidget(1, body)
        if len(shapes) > 1:
            form.addRow(QLabel(f"{len(shapes)} shapes selected"))
        else:
            self._add_geometry_fields(form, shapes[0])
        self._add_common_fields(form, shapes)
        self.refresh()

    # ------------------------------------------------------------------ field builders
    def _length(self, form: QFormLayout, key: str, label: str) -> LengthEdit:
        w = LengthEdit(self.signals)
        w.setObjectName(f"prop_{key}")
        self.fields[key] = w
        form.addRow(label, w)
        return w

    def _length_field(self, form: QFormLayout, key: str, label: str, attr: str) -> None:
        """A length field bound to the shape attribute ``attr`` (mm)."""
        w = self._length(form, key, label)
        w.committed.connect(lambda mm: self._commit(lambda s: s.model_copy(update={attr: mm})))
        self._loaders.append(lambda s: w.set_value_mm(float(getattr(s, attr))))

    def _add_geometry_fields(self, form: QFormLayout, shape: Shape) -> None:
        # position: the lower-left corner of the bounding box, in the machine frame
        for axis, label in ((0, "X"), (1, "Y")):
            w = self._length(form, "xy"[axis], label)
            w.committed.connect(partial(self._move_to, axis))
            self._loaders.append(partial(self._load_pos, w, axis=axis))
        if isinstance(shape, RectShape):
            self._length_field(form, "w", "Width", "w")
            self._length_field(form, "h", "Height", "h")
            self._length_field(form, "corner_radius", "Corner radius", "corner_radius")
        elif isinstance(shape, EllipseShape):
            self._length_field(form, "rx", "Radius X", "rx")
            self._length_field(form, "ry", "Radius Y", "ry")
        elif isinstance(shape, PolygonShape):
            self._add_polygon_fields(form)
        elif isinstance(shape, ImageShape):
            self._length_field(form, "w_mm", "Width", "w_mm")
            self._length_field(form, "h_mm", "Height", "h_mm")
        elif isinstance(shape, TextShape):
            self._add_text_fields(form)

    def _add_polygon_fields(self, form: QFormLayout) -> None:
        sides = QSpinBox()
        sides.setRange(3, 64)
        sides.setObjectName("prop_sides")
        self.fields["sides"] = sides
        form.addRow("Sides", sides)
        sides.editingFinished.connect(
            lambda: self._commit(lambda s: s.model_copy(update={"sides": sides.value()}))
        )
        self._loaders.append(lambda s: _set(sides, getattr(s, "sides", 3)))
        self._length_field(form, "radius", "Radius", "radius")
        ratio = QDoubleSpinBox()
        ratio.setRange(0.0, 0.99)
        ratio.setDecimals(2)
        ratio.setSingleStep(0.05)
        ratio.setSpecialValueText("off")
        ratio.setObjectName("prop_star_inner_ratio")
        self.fields["star_inner_ratio"] = ratio
        form.addRow("Star inner ratio", ratio)
        ratio.editingFinished.connect(
            lambda: self._commit(
                lambda s: s.model_copy(
                    update={"star_inner_ratio": ratio.value() if ratio.value() > 0 else None}
                )
            )
        )
        self._loaders.append(lambda s: _set(ratio, getattr(s, "star_inner_ratio", None) or 0.0))

    def _add_text_fields(self, form: QFormLayout) -> None:
        """Text edits recompute the cached outline (``retext``) in the same undo step."""
        text = QLineEdit()
        text.setObjectName("prop_text")
        self.fields["text"] = text
        form.addRow("Text", text)
        text.editingFinished.connect(
            lambda: self._commit(lambda s: retext(_as_text(s), text=text.text()))
        )
        self._loaders.append(lambda s: _set(text, _as_text(s).text))
        family = QComboBox()
        family.setEditable(True)
        family.addItems(available_families())
        family.setObjectName("prop_font_family")
        self.fields["font_family"] = family
        form.addRow("Font", family)
        family.activated.connect(
            lambda _i: self._commit(lambda s: retext(_as_text(s), font_family=family.currentText()))
        )
        self._loaders.append(lambda s: _set(family, _as_text(s).font_family))
        size = self._length(form, "size_mm", "Size")
        size.committed.connect(lambda mm: self._commit(lambda s: retext(_as_text(s), size_mm=mm)))
        self._loaders.append(lambda s: size.set_value_mm(_as_text(s).size_mm))
        align = QComboBox()
        align.addItems(["left", "center", "right"])
        align.setObjectName("prop_align")
        self.fields["align"] = align
        form.addRow("Align", align)
        align.activated.connect(
            lambda _i: self._commit(lambda s: retext(_as_text(s), align=align.currentText()))
        )
        self._loaders.append(lambda s: _set(align, _as_text(s).align))

    def _add_common_fields(self, form: QFormLayout, shapes: list[Shape]) -> None:
        layer = QComboBox()
        layer.setObjectName("prop_layer")
        self.fields["layer"] = layer
        form.addRow("Layer", layer)
        layer.activated.connect(lambda _i: self._set_layer(layer.currentData()))
        locked = QCheckBox("Locked")
        locked.setObjectName("prop_locked")
        self.fields["locked"] = locked
        form.addRow(locked)
        locked.clicked.connect(
            lambda on: self._commit_all(lambda s: s.model_copy(update={"locked": on}))
        )
        self._loaders.append(lambda s: self._load_common(layer, locked, s))

    # ------------------------------------------------------------------ loading
    def refresh(self) -> None:
        """Re-read the selected shapes into the fields (e.g. after an edit or a unit switch)."""
        shapes = self.selected()
        if tuple(s.id for s in shapes) != self._ids:
            self._ids = tuple(s.id for s in shapes)
            self._rebuild(shapes)
            return
        if not shapes:
            return
        layer = self.fields["layer"]
        assert isinstance(layer, QComboBox)
        layer.blockSignals(True)
        layer.clear()
        for la in self.service.document.layers:
            layer.addItem(la.name, la.id)
        layer.blockSignals(False)
        lead = shapes[0]
        for load in self._loaders:
            load(lead)
        if len(shapes) > 1:
            same = len({s.layer_id for s in shapes}) == 1
            if not same:
                layer.setCurrentIndex(-1)

    def _load_pos(self, w: LengthEdit, shape: Shape, axis: int = 0) -> None:
        box = ops.shape_rect(shape)
        w.set_value_mm(0.0 if box is None else (box.x0, box.y0)[axis])

    def _load_common(self, layer: QComboBox, locked: QCheckBox, shape: Shape) -> None:
        i = layer.findData(shape.layer_id)
        layer.setCurrentIndex(i)
        locked.blockSignals(True)
        locked.setChecked(shape.locked)
        locked.blockSignals(False)

    # ------------------------------------------------------------------ commits
    def _commit_all(self, change: Callable[[Shape], Shape], text: str = "Edit properties") -> None:
        shapes = self.selected()
        try:
            new = [ops.validated(change(s)) for s in shapes]
            self.editor.update_shapes(new, text)
        except ValueError:  # the model refused the value (non-positive size, ...)
            self.refresh()

    def _commit(self, change: Callable[[Shape], Shape]) -> None:
        shapes = self.selected()
        if len(shapes) != 1:
            return
        self._commit_all(change)

    def _set_layer(self, layer_id: str | None) -> None:
        if layer_id is not None:
            self._commit_all(lambda s: s.model_copy(update={"layer_id": layer_id}), "Change layer")

    def _move_to(self, axis: int, mm: float) -> None:
        shapes = self.selected()
        if len(shapes) != 1:
            return
        box = ops.shape_rect(shapes[0])
        if box is None:
            return
        delta = mm - (box.x0, box.y0)[axis]
        ids = [shapes[0].id]
        if axis == 0:
            self.editor.move_shapes(ids, delta, 0.0)
        else:
            self.editor.move_shapes(ids, 0.0, delta)
        self.refresh()


def _set(w: QWidget, value: object) -> None:
    """Set a field's value without firing its change signals."""
    w.blockSignals(True)
    try:
        if isinstance(w, QLineEdit):
            w.setText(str(value))
        elif isinstance(w, QComboBox):
            i = w.findText(str(value))
            if i >= 0:
                w.setCurrentIndex(i)
            else:
                w.setEditText(str(value))
        elif isinstance(w, QSpinBox):
            w.setValue(int(value))  # type: ignore[call-overload]
        elif isinstance(w, QDoubleSpinBox):
            w.setValue(float(value))  # type: ignore[arg-type]
    finally:
        w.blockSignals(False)


def _as_text(shape: Shape) -> TextShape:
    if not isinstance(shape, TextShape):
        raise TypeError("not a text shape")
    return shape
