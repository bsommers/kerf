"""The canvas: scene in mm with Y up (machine frame), a view that flips Y, rulers and grid.

Scene point (x, y) is x mm right of and y mm above the machine origin. The view transform is
``scale(s, -s)``, so a larger y is higher on screen. Rulers, grid and cursor read-out use the
display unit; the model is never touched by unit changes.
"""

from __future__ import annotations

import math
from typing import Protocol
from uuid import UUID

import shiboken6
from PySide6.QtCore import QLineF, QPoint, QPointF, QRect, QRectF, Qt, Signal
from PySide6.QtGui import (
    QBrush,
    QColor,
    QFont,
    QKeyEvent,
    QMouseEvent,
    QPainter,
    QPen,
    QResizeEvent,
    QTransform,
    QWheelEvent,
)
from PySide6.QtWidgets import (
    QGraphicsItem,
    QGraphicsScene,
    QGraphicsView,
    QGridLayout,
    QWidget,
)

from kerf.core.assets import AssetStore
from kerf.core.document import Document, Shape
from kerf.core.machine import Fixture, MachineProfile
from kerf.core.units import Unit, format_length, from_mm, to_mm
from kerf.gui.items import ShapeGraphicsItem, build_item, cosmetic_pen
from kerf.gui.signals import GuiSignals

MIN_PX_PER_MM = 0.05
MAX_PX_PER_MM = 400.0
SCENE_EXTENT_MM = 20000.0  # generous so panning and zooming never hit a scroll limit
RULER_PX = 24
ZOOM_STEP = 1.25
AA_MAX_ITEMS = 1500


class ViewTool(Protocol):
    """An interactive tool: each handler returns True when it consumed the event."""

    def press(self, pos: QPointF, event: QMouseEvent) -> bool: ...

    def move(self, pos: QPointF, event: QMouseEvent) -> bool: ...

    def release(self, pos: QPointF, event: QMouseEvent) -> bool: ...

    def double_click(self, pos: QPointF, event: QMouseEvent) -> bool: ...

    def key(self, event: QKeyEvent) -> bool: ...


def nice_step(min_step: float) -> float:
    """Smallest 1-2-5 x 10^n value that is >= ``min_step``."""
    if not min_step > 0:
        raise ValueError("min_step must be positive")
    exp = math.floor(math.log10(min_step))
    for m in (1, 2, 5, 10):
        step = m * 10.0**exp
        if step >= min_step * (1 - 1e-9):
            return step
    raise AssertionError("unreachable")


def grid_step_mm(px_per_mm: float, unit: Unit, min_px: float = 12.0) -> float:
    """Grid spacing in mm: a 1-2-5 step in the display unit that is >= ``min_px`` on screen."""
    px_per_unit = px_per_mm * to_mm(1.0, unit)
    return to_mm(nice_step(min_px / px_per_unit), unit)


class CanvasScene(QGraphicsScene):
    """Bed, fixture and grid are painted as background; shapes are items keyed by shape id."""

    def __init__(
        self,
        machine: MachineProfile,
        fixture: Fixture | None,
        signals: GuiSignals,
        assets: AssetStore,
        doc: Document,
    ) -> None:
        super().__init__()
        self.machine = machine
        self.fixture = fixture
        self.signals = signals
        self.assets = assets
        self.show_grid = True
        self.background_item: QGraphicsItem | None = None
        self.wrap_height_mm: float | None = None  # rotary: the object's circumference
        self.items_by_id: dict[UUID, ShapeGraphicsItem] = {}
        self._colors: dict[str, str] = {}
        self.setSceneRect(
            -SCENE_EXTENT_MM / 2, -SCENE_EXTENT_MM / 2, SCENE_EXTENT_MM, SCENE_EXTENT_MM
        )
        self.setItemIndexMethod(QGraphicsScene.ItemIndexMethod.BspTreeIndex)
        signals.unit_changed.connect(
            lambda _u: self.invalidate(layers=self.SceneLayer.BackgroundLayer)
        )
        signals.document_changed.connect(self.on_document_changed)
        self.load(doc)

    # ------------------------------------------------------------------ geometry
    @property
    def bed_rect(self) -> QRectF:
        return QRectF(0.0, 0.0, self.machine.bed_w_mm, self.machine.bed_h_mm)

    @property
    def fixture_rect(self) -> QRectF | None:
        f = self.fixture
        return None if f is None else QRectF(f.x_mm, f.y_mm, f.w_mm, f.h_mm)

    # ------------------------------------------------------------------ document sync
    def set_background_item(self, item: QGraphicsItem | None) -> None:
        """Install (or remove) the camera overlay: kept below the shapes and across ``load``."""
        old = self.background_item
        if old is not None and old.scene() is self:
            self.removeItem(old)
        self.background_item = item
        if item is not None:
            self.addItem(item)

    def load(self, doc: Document) -> None:
        self.items_by_id.clear()  # before clear(): its selectionChanged must not see dead items
        bg = self.background_item
        if bg is not None and bg.scene() is self:
            self.removeItem(bg)  # clear() would delete it
        self.clear()
        if bg is not None:
            self.addItem(bg)
        self._colors = {la.id: la.color for la in doc.layers}
        self._set_wrap(doc)
        for s in doc.shapes:
            self._add(s)

    def _add(self, shape: Shape) -> None:
        item = build_item(shape, self._colors[shape.layer_id], self.assets)
        self.addItem(item)
        self.items_by_id[item.shape_id] = item

    def selected_ids(self) -> set[UUID]:
        return {
            it.shape_id
            for it in self.items_by_id.values()
            if shiboken6.isValid(it) and it.isSelected()
        }

    def select_ids(self, ids: set[UUID]) -> None:
        for sid, it in self.items_by_id.items():
            it.setSelected(sid in ids and bool(it.flags() & it.GraphicsItemFlag.ItemIsSelectable))

    def _set_wrap(self, doc: Document) -> None:
        rot = doc.rotary
        wrap = math.pi * rot.object_diameter_mm if rot is not None and rot.enabled else None
        if wrap != self.wrap_height_mm:
            self.wrap_height_mm = wrap
            self.invalidate(layers=self.SceneLayer.BackgroundLayer)

    def on_document_changed(self, old: Document, new: Document) -> None:
        """Sync items to ``new``, keeping the selection (one ``selectionChanged`` at most)."""
        self._set_wrap(new)
        before = self.selected_ids() if old.id == new.id else set()
        had = self.selected_ids()
        blocked = self.blockSignals(True)
        try:
            self._sync_items(old, new)
            self.select_ids(before)
        finally:
            self.blockSignals(blocked)
        if self.selected_ids() != had:
            self.selectionChanged.emit()

    def _sync_items(self, old: Document, new: Document) -> None:
        colors = {la.id: la.color for la in new.layers}
        recolor = colors != self._colors
        self._colors = colors
        if old.id != new.id:  # a different document: rebuild
            self.load(new)
            return
        keep: set[UUID] = set()
        for s in new.shapes:
            keep.add(s.id)
            cur = self.items_by_id.get(s.id)
            if cur is None:
                self._add(s)
            elif cur.model is not s and cur.model != s:
                self.removeItem(cur)
                self._add(s)
            elif recolor:
                cur.set_color(colors[s.layer_id])
        for sid in [k for k in self.items_by_id if k not in keep]:
            self.removeItem(self.items_by_id.pop(sid))
        if recolor:
            for s in new.shapes:
                self.items_by_id[s.id].set_color(colors[s.layer_id])

    # ------------------------------------------------------------------ painting
    def drawBackground(self, painter: QPainter, rect: QRectF | QRect) -> None:  # noqa: N802
        rect = QRectF(rect)
        painter.fillRect(rect, QColor("#2b2b2b"))
        bed = self.bed_rect
        painter.fillRect(bed, QColor("#3a3a3a"))
        if self.show_grid:
            self._draw_grid(painter, rect.intersected(bed))
        painter.setBrush(Qt.BrushStyle.NoBrush)
        pen = cosmetic_pen("#9aa0a6")
        pen.setWidth(2)
        painter.setPen(pen)
        painter.drawRect(bed)
        fx = self.fixture_rect
        if fx is not None:
            painter.setPen(cosmetic_pen("#d9a441", dashed=True))
            painter.setBrush(QBrush(QColor(217, 164, 65, 28)))
            painter.drawRect(fx)
        if self.wrap_height_mm is not None:  # rotary wrap band: design Y 0..circumference
            painter.setPen(cosmetic_pen("#41b3d9", dashed=True))
            painter.setBrush(QBrush(QColor(65, 179, 217, 36)))
            painter.drawRect(QRectF(0.0, 0.0, self.machine.bed_w_mm, self.wrap_height_mm))

    def _px_per_mm(self, painter: QPainter) -> float:
        return abs(painter.worldTransform().m11()) or 1.0

    def _draw_grid(self, painter: QPainter, area: QRectF) -> None:
        if area.isEmpty():
            return
        step = grid_step_mm(self._px_per_mm(painter), self.signals.unit)
        minor: list[QLineF] = []
        major: list[QLineF] = []
        x0 = math.floor(area.left() / step)
        x1 = math.ceil(area.right() / step)
        y0 = math.floor(area.top() / step)
        y1 = math.ceil(area.bottom() / step)
        for i in range(x0, x1 + 1):
            line = QLineF(i * step, area.top(), i * step, area.bottom())
            (major if i % 5 == 0 else minor).append(line)
        for j in range(y0, y1 + 1):
            line = QLineF(area.left(), j * step, area.right(), j * step)
            (major if j % 5 == 0 else minor).append(line)
        painter.setPen(cosmetic_pen("#444444"))
        painter.drawLines(minor)
        painter.setPen(cosmetic_pen("#5a5a5a"))
        painter.drawLines(major)


class CanvasView(QGraphicsView):
    """Y-up view with zoom-to-cursor (wheel) and pan (middle button)."""

    cursor_moved = Signal(QPointF)  # scene mm
    view_changed = Signal()

    def __init__(self, scene: CanvasScene) -> None:
        super().__init__(scene)
        self._px_per_mm = 2.0
        self._pan_from: QPoint | None = None
        self.setMouseTracking(True)
        self.setTransformationAnchor(QGraphicsView.ViewportAnchor.NoAnchor)
        self.setResizeAnchor(QGraphicsView.ViewportAnchor.NoAnchor)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.update_quality()
        scene.signals.document_changed.connect(lambda _o, _n: self.update_quality())
        self.setViewportUpdateMode(QGraphicsView.ViewportUpdateMode.MinimalViewportUpdate)
        self.setOptimizationFlags(
            QGraphicsView.OptimizationFlag.DontSavePainterState
            | QGraphicsView.OptimizationFlag.DontAdjustForAntialiasing
        )
        self.setDragMode(QGraphicsView.DragMode.NoDrag)
        self.tool: ViewTool | None = None  # the active interactive tool, set by kerf.gui.tools
        self._apply_scale()
        self.centerOn(scene.bed_rect.center())

    def update_quality(self) -> None:
        """Antialias unless the scene is big: 5k+ shapes must pan and zoom within a frame."""
        few = len(self.canvas_scene.items_by_id) <= AA_MAX_ITEMS
        self.setRenderHint(QPainter.RenderHint.Antialiasing, few)

    @property
    def canvas_scene(self) -> CanvasScene:
        scene = self.scene()
        assert isinstance(scene, CanvasScene)
        return scene

    @property
    def px_per_mm(self) -> float:
        return self._px_per_mm

    def _apply_scale(self) -> None:
        self.setTransform(QTransform.fromScale(self._px_per_mm, -self._px_per_mm))

    def _notify(self) -> None:
        self.view_changed.emit()

    # ------------------------------------------------------------------ navigation
    def zoom_at(self, view_pos: QPoint, factor: float) -> None:
        """Zoom by ``factor`` keeping the scene point under ``view_pos`` where it is."""
        anchor = self.mapToScene(view_pos)
        self._px_per_mm = min(MAX_PX_PER_MM, max(MIN_PX_PER_MM, self._px_per_mm * factor))
        self._apply_scale()
        shift = self.mapFromScene(anchor) - view_pos
        self.horizontalScrollBar().setValue(self.horizontalScrollBar().value() + shift.x())
        self.verticalScrollBar().setValue(self.verticalScrollBar().value() + shift.y())
        self._notify()

    def pan_by(self, dx_px: int, dy_px: int) -> None:
        """Drag the content by (dx, dy) device pixels."""
        self.horizontalScrollBar().setValue(self.horizontalScrollBar().value() - dx_px)
        self.verticalScrollBar().setValue(self.verticalScrollBar().value() - dy_px)
        self._notify()

    def fit_rect(self, rect: QRectF, margin_px: int = 24) -> None:
        vp = self.viewport().size()
        sx = max(1, vp.width() - 2 * margin_px) / rect.width()
        sy = max(1, vp.height() - 2 * margin_px) / rect.height()
        self._px_per_mm = min(MAX_PX_PER_MM, max(MIN_PX_PER_MM, min(sx, sy)))
        self._apply_scale()
        self.centerOn(rect.center())
        self._notify()

    def fit_bed(self) -> None:
        self.fit_rect(self.canvas_scene.bed_rect)

    # ------------------------------------------------------------------ events
    def wheelEvent(self, event: QWheelEvent) -> None:  # noqa: N802
        steps = event.angleDelta().y() / 120.0
        if steps:
            self.zoom_at(event.position().toPoint(), ZOOM_STEP**steps)
        event.accept()

    def mousePressEvent(self, event: QMouseEvent) -> None:  # noqa: N802
        if event.button() == Qt.MouseButton.MiddleButton:
            self._pan_from = event.position().toPoint()
            self.setCursor(Qt.CursorShape.ClosedHandCursor)
            event.accept()
            return
        if self._tool_takes(event, "press"):
            return
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event: QMouseEvent) -> None:  # noqa: N802
        pos = event.position().toPoint()
        if self._pan_from is not None:
            d = pos - self._pan_from
            self._pan_from = pos
            self.pan_by(d.x(), d.y())
            event.accept()
        elif not self._tool_takes(event, "move"):
            super().mouseMoveEvent(event)
        self.cursor_moved.emit(self.mapToScene(pos))

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:  # noqa: N802
        if event.button() == Qt.MouseButton.MiddleButton and self._pan_from is not None:
            self._pan_from = None
            self.unsetCursor()
            event.accept()
            return
        if self._tool_takes(event, "release"):
            return
        super().mouseReleaseEvent(event)

    def mouseDoubleClickEvent(self, event: QMouseEvent) -> None:  # noqa: N802
        if not self._tool_takes(event, "double_click"):
            super().mouseDoubleClickEvent(event)

    def keyPressEvent(self, event: QKeyEvent) -> None:  # noqa: N802
        if self.tool is not None and self.tool.key(event):
            event.accept()
            return
        super().keyPressEvent(event)

    def _tool_takes(self, event: QMouseEvent, which: str) -> bool:
        """Offer a mouse event to the active tool; True when the tool consumed it."""
        tool = self.tool
        if tool is None:
            return False
        handler = getattr(tool, which)
        if bool(handler(self.mapToScene(event.position().toPoint()), event)):
            event.accept()
            return True
        return False

    def resizeEvent(self, event: QResizeEvent) -> None:  # noqa: N802
        super().resizeEvent(event)
        self._notify()

    def scrollContentsBy(self, dx: int, dy: int) -> None:  # noqa: N802
        super().scrollContentsBy(dx, dy)
        self._notify()


class Ruler(QWidget):
    """A ruler along the top (horizontal) or left (vertical) edge, in the display unit."""

    def __init__(self, view: CanvasView, horizontal: bool, signals: GuiSignals) -> None:
        super().__init__()
        self.view = view
        self.horizontal = horizontal
        self.signals = signals
        if horizontal:
            self.setFixedHeight(RULER_PX)
        else:
            self.setFixedWidth(RULER_PX)
        self._font = QFont()
        self._font.setPixelSize(9)
        self.cursor_mm: float | None = None

    def ticks(self) -> list[tuple[float, str]]:
        """(position in mm, label) for each labelled tick across the visible span."""
        unit = self.signals.unit
        vp = self.view.viewport()
        a = self.view.mapToScene(QPoint(0, 0))
        b = self.view.mapToScene(QPoint(vp.width(), vp.height()))
        lo, hi = (a.x(), b.x()) if self.horizontal else (b.y(), a.y())
        step_mm = grid_step_mm(self.view.px_per_mm, unit, min_px=48.0)
        step_u = from_mm(step_mm, unit)
        decimals = max(0, -math.floor(math.log10(step_u) + 1e-9))
        first = math.ceil(from_mm(lo, unit) / step_u)
        last = math.floor(from_mm(hi, unit) / step_u)
        return [
            (to_mm(i * step_u, unit), f"{i * step_u:.{decimals}f}") for i in range(first, last + 1)
        ]

    def paintEvent(self, _event: object) -> None:  # noqa: N802
        p = QPainter(self)
        p.fillRect(self.rect(), QColor("#202225"))
        p.setPen(QPen(QColor("#c0c4c8")))
        p.setFont(self._font)
        for mm, label in self.ticks():
            if self.horizontal:
                x = self.view.mapFromScene(QPointF(mm, 0.0)).x()
                p.drawLine(x, RULER_PX - 8, x, RULER_PX)
                p.drawText(x + 2, 10, label)
            else:
                y = self.view.mapFromScene(QPointF(0.0, mm)).y()
                p.drawLine(RULER_PX - 8, y, RULER_PX, y)
                p.save()
                p.translate(10, y - 2)
                p.rotate(-90)
                p.drawText(0, 0, label)
                p.restore()
        p.end()


class CanvasWidget(QWidget):
    """The view framed by a horizontal and a vertical ruler."""

    def __init__(self, scene: CanvasScene) -> None:
        super().__init__()
        self.view = CanvasView(scene)
        signals = scene.signals
        self.top_ruler = Ruler(self.view, True, signals)
        self.left_ruler = Ruler(self.view, False, signals)
        corner = QWidget()
        corner.setFixedSize(RULER_PX, RULER_PX)
        lay = QGridLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(0)
        lay.addWidget(corner, 0, 0)
        lay.addWidget(self.top_ruler, 0, 1)
        lay.addWidget(self.left_ruler, 1, 0)
        lay.addWidget(self.view, 1, 1)
        self.view.view_changed.connect(self._refresh_rulers)
        signals.unit_changed.connect(lambda _u: self._refresh_rulers())

    def _refresh_rulers(self) -> None:
        self.top_ruler.update()
        self.left_ruler.update()

    def format_point(self, pt: QPointF) -> str:
        unit = self.view.canvas_scene.signals.unit
        return f"X {format_length(pt.x(), unit)}   Y {format_length(pt.y(), unit)}"
