"""Canvas tools: select/move, draw each primitive, Bezier paths, and arrange commands.

Tools see the view's mouse events in scene coordinates (mm, Y up). They never touch the
model directly: every change is pushed through ``DocumentEditor`` so it is one undo step.
"""

from __future__ import annotations

import uuid
from collections.abc import Callable
from dataclasses import dataclass
from functools import partial
from pathlib import Path
from typing import TYPE_CHECKING

import shiboken6
from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import QAction, QActionGroup, QKeyEvent, QMouseEvent, QPainterPath
from PySide6.QtWidgets import QFileDialog, QGraphicsPathItem, QToolBar

from kerf.app import edit_ops as ops
from kerf.app.commands import REGISTRY
from kerf.core.document import PathShape, Shape
from kerf.core.geometry import Pt, compose, flatten_path, translate
from kerf.gui.canvas import CanvasScene, CanvasView
from kerf.gui.items import ImageItem, ShapeItem, cosmetic_pen, shape_path
from kerf.gui.signals import GuiSignals
from kerf.gui.undo import DocumentEditor
from kerf.importers import import_file

if TYPE_CHECKING:
    from kerf.gui.main_window import MainWindow

PICK_PX = 5.0  # click tolerance in screen pixels
MIN_DRAG_MM = 0.01


@dataclass
class DrawContext:
    """What a tool needs: the canvas, the editor, and which layer new shapes go on."""

    view: CanvasView
    scene: CanvasScene
    editor: DocumentEditor
    signals: GuiSignals
    layer_id: Callable[[], str]


def _pt(p: QPointF) -> Pt:
    return Pt(p.x(), p.y())


class Tool:
    """Base class: a tool that handles nothing."""

    name = ""

    def __init__(self, ctx: DrawContext) -> None:
        self.ctx = ctx
        self._preview: QGraphicsPathItem | None = None

    @staticmethod
    def is_left(event: QMouseEvent) -> bool:
        return event.button() == Qt.MouseButton.LeftButton

    # ---- lifecycle
    def activate(self) -> None:
        self.ctx.view.setCursor(Qt.CursorShape.ArrowCursor)

    def deactivate(self) -> None:
        self.cancel()

    def cancel(self) -> None:
        self.clear_preview()

    # ---- preview overlay (not part of the model; removed when the tool lets go)
    def show_preview(self, path: QPainterPath) -> None:
        if self._preview is None or not shiboken6.isValid(self._preview):
            item = QGraphicsPathItem()
            item.setPen(cosmetic_pen("#ffd34d", dashed=True))
            item.setZValue(1e6)
            self.ctx.scene.addItem(item)
            self._preview = item
        self._preview.setPath(path)

    def clear_preview(self) -> None:
        item, self._preview = self._preview, None
        if item is not None and shiboken6.isValid(item) and item.scene() is not None:
            item.scene().removeItem(item)

    # ---- events (return True when consumed)
    def press(self, pos: QPointF, event: QMouseEvent) -> bool:
        return False

    def move(self, pos: QPointF, event: QMouseEvent) -> bool:
        return False

    def release(self, pos: QPointF, event: QMouseEvent) -> bool:
        return False

    def double_click(self, pos: QPointF, event: QMouseEvent) -> bool:
        return False

    def key(self, event: QKeyEvent) -> bool:
        if event.key() == Qt.Key.Key_Escape:
            self.cancel()
            return True
        return False


# --------------------------------------------------------------------------- select / move
class SelectTool(Tool):
    """Click or rubber-band to select (groups select together); drag to move; Delete removes."""

    name = "select"

    def __init__(self, ctx: DrawContext) -> None:
        super().__init__(ctx)
        self._start: QPointF | None = None
        self._moving: list[ShapeItem | ImageItem] = []
        self._band = False

    def _tol(self) -> float:
        return PICK_PX / self.ctx.view.px_per_mm

    def hit(self, pos: QPointF) -> ShapeItem | ImageItem | None:
        """The topmost selectable item at ``pos``: near its outline, else inside a closed shape."""
        tol = self._tol()
        area = QRectF(pos.x() - tol, pos.y() - tol, 2 * tol, 2 * tol)
        for it in self.ctx.scene.items(area, Qt.ItemSelectionMode.IntersectsItemShape):
            if isinstance(it, (ShapeItem, ImageItem)) and self._selectable(it):
                return it
        inside = [
            it
            for it in self.ctx.scene.items_by_id.values()
            if self._selectable(it)
            and it.sceneBoundingRect().contains(pos)
            and self._covers(it, pos)
        ]
        if not inside:
            return None
        return min(
            inside, key=lambda it: it.sceneBoundingRect().width() * it.sceneBoundingRect().height()
        )

    @staticmethod
    def _selectable(it: ShapeItem | ImageItem) -> bool:
        return bool(it.flags() & it.GraphicsItemFlag.ItemIsSelectable)

    @staticmethod
    def _covers(it: ShapeItem | ImageItem, pos: QPointF) -> bool:
        if isinstance(it, ImageItem):
            return True
        return it.path().contains(pos)

    def _expand(self, ids: set[uuid.UUID]) -> set[uuid.UUID]:
        return ops.expand_groups(self.ctx.editor.service.document.shapes, ids)

    def press(self, pos: QPointF, event: QMouseEvent) -> bool:
        if not self.is_left(event):
            return False
        scene = self.ctx.scene
        item = self.hit(pos)
        toggle = bool(event.modifiers() & Qt.KeyboardModifier.ShiftModifier)
        self._start = pos
        if item is None:
            self._band = True
            if not toggle:
                scene.select_ids(set())
            return True
        ids = self._expand({item.shape_id})
        current = scene.selected_ids()
        if toggle:
            scene.select_ids(current - ids if ids <= current else current | ids)
            self._start = None
            return True
        if item.shape_id not in current:
            scene.select_ids(ids)
        self._moving = [scene.items_by_id[i] for i in scene.selected_ids()]
        return True

    def move(self, pos: QPointF, event: QMouseEvent) -> bool:
        if self._start is None:
            return False
        d = pos - self._start
        if self._band:
            self.show_preview(self._band_path(pos))
        else:
            for it in self._moving:
                if shiboken6.isValid(it):
                    it.setPos(d)
        return True

    def _band_path(self, pos: QPointF) -> QPainterPath:
        assert self._start is not None
        path = QPainterPath()
        path.addRect(QRectF(self._start, pos).normalized())
        return path

    def release(self, pos: QPointF, event: QMouseEvent) -> bool:
        if self._start is None or not self.is_left(event):
            return False
        start, self._start = self._start, None
        d = pos - start
        scene = self.ctx.scene
        if self._band:
            self._band = False
            self.clear_preview()
            rect = QRectF(start, pos).normalized()
            if rect.width() > self._tol() or rect.height() > self._tol():
                hits = {
                    it.shape_id
                    for it in scene.items(rect, Qt.ItemSelectionMode.IntersectsItemShape)
                    if isinstance(it, (ShapeItem, ImageItem)) and self._selectable(it)
                }
                shift = bool(event.modifiers() & Qt.KeyboardModifier.ShiftModifier)
                base = scene.selected_ids() if shift else set()
                scene.select_ids(base | self._expand(hits))
            return True
        moving, self._moving = self._moving, []
        for it in moving:
            if shiboken6.isValid(it):
                it.setPos(0.0, 0.0)
        if moving and (abs(d.x()) > MIN_DRAG_MM or abs(d.y()) > MIN_DRAG_MM):
            self.ctx.editor.move_shapes([it.shape_id for it in moving], d.x(), d.y())
        return True

    def key(self, event: QKeyEvent) -> bool:
        if event.key() in (Qt.Key.Key_Delete, Qt.Key.Key_Backspace):
            ids = sorted(self.ctx.scene.selected_ids(), key=str)
            if ids:
                self.ctx.editor.remove_shapes(ids)
            return True
        if event.key() == Qt.Key.Key_Escape:
            self.ctx.scene.select_ids(set())
            return True
        return False

    def cancel(self) -> None:
        for it in self._moving:
            if shiboken6.isValid(it):
                it.setPos(0.0, 0.0)
        self._moving, self._start, self._band = [], None, False
        self.clear_preview()


# --------------------------------------------------------------------------- drag-to-draw
class DragDrawTool(Tool):
    """Press, drag, release: ``build`` turns the two points into a shape (or None)."""

    label = "shape"

    def __init__(self, ctx: DrawContext) -> None:
        super().__init__(ctx)
        self._start: QPointF | None = None

    def build(self, layer_id: str, a: Pt, b: Pt) -> Shape | None:
        raise NotImplementedError

    def activate(self) -> None:
        self.ctx.view.setCursor(Qt.CursorShape.CrossCursor)

    def press(self, pos: QPointF, event: QMouseEvent) -> bool:
        if not self.is_left(event):
            return False
        self._start = pos
        return True

    def move(self, pos: QPointF, event: QMouseEvent) -> bool:
        if self._start is None:
            return False
        shape = self.build(self.ctx.layer_id(), _pt(self._start), _pt(pos))
        if shape is None:
            self.clear_preview()
        else:
            self.show_preview(shape_path(shape))
        return True

    def release(self, pos: QPointF, event: QMouseEvent) -> bool:
        if self._start is None or not self.is_left(event):
            return False
        start, self._start = self._start, None
        self.clear_preview()
        shape = self.build(self.ctx.layer_id(), _pt(start), _pt(pos))
        if shape is not None:
            self.ctx.editor.add_shapes([shape], f"Draw {self.label}")
            self.ctx.scene.select_ids({shape.id})
        return True

    def cancel(self) -> None:
        self._start = None
        self.clear_preview()


class RectTool(DragDrawTool):
    name = "rect"
    label = "rectangle"

    def build(self, layer_id: str, a: Pt, b: Pt) -> Shape | None:
        return ops.make_rect(layer_id, a, b)


class EllipseTool(DragDrawTool):
    name = "ellipse"
    label = "ellipse"

    def build(self, layer_id: str, a: Pt, b: Pt) -> Shape | None:
        return ops.make_ellipse(layer_id, a, b)


class PolygonTool(DragDrawTool):
    """Drag from the centre to a vertex; with ``star_ratio`` it draws a star."""

    def __init__(self, ctx: DrawContext, sides: int = 5, star_ratio: float | None = None) -> None:
        super().__init__(ctx)
        self.sides = sides
        self.star_ratio = star_ratio
        self.name = "star" if star_ratio is not None else "polygon"
        self.label = self.name

    def build(self, layer_id: str, a: Pt, b: Pt) -> Shape | None:
        return ops.make_polygon(layer_id, a, b, self.sides, self.star_ratio)


# --------------------------------------------------------------------------- Bezier path
class PathTool(Tool):
    """Click for a corner, click-drag for a smooth node (drag sets its handle).

    Enter or double-click finishes an open path, clicking the first node closes it, and Esc
    cancels.
    """

    name = "path"

    def __init__(self, ctx: DrawContext) -> None:
        super().__init__(ctx)
        self.nodes: list[ops.BezierNode] = []
        self._dragging = False
        self._cursor: Pt | None = None

    def activate(self) -> None:
        self.ctx.view.setCursor(Qt.CursorShape.CrossCursor)

    def _tol(self) -> float:
        return PICK_PX / self.ctx.view.px_per_mm

    def _refresh(self) -> None:
        nodes = list(self.nodes)
        if self._cursor is not None and nodes and not self._dragging:
            nodes.append((self._cursor, None))
        d = ops.bezier_path_d(nodes)
        path = QPainterPath()
        if d:
            for poly in flatten_path(d, 0.05):
                pts = poly.pts
                path.moveTo(pts[0].x, pts[0].y)
                for p in pts[1:]:
                    path.lineTo(p.x, p.y)
        for anchor, _h in self.nodes:  # mark the nodes
            path.addEllipse(QPointF(anchor.x, anchor.y), self._tol() / 2, self._tol() / 2)
        self.show_preview(path)

    def press(self, pos: QPointF, event: QMouseEvent) -> bool:
        if not self.is_left(event):
            return False
        here = _pt(pos)
        if len(self.nodes) >= 3:
            first = self.nodes[0][0]
            if abs(first.x - here.x) <= self._tol() and abs(first.y - here.y) <= self._tol():
                self.finish(closed=True)
                return True
        self.nodes.append((here, None))
        self._dragging = True
        self._refresh()
        return True

    def move(self, pos: QPointF, event: QMouseEvent) -> bool:
        if not self.nodes:
            return False
        here = _pt(pos)
        if self._dragging:
            anchor = self.nodes[-1][0]
            far = abs(here.x - anchor.x) > self._tol() or abs(here.y - anchor.y) > self._tol()
            self.nodes[-1] = (anchor, here if far else None)
        else:
            self._cursor = here
        self._refresh()
        return True

    def release(self, pos: QPointF, event: QMouseEvent) -> bool:
        if not self._dragging:
            return False
        self._dragging = False
        self._refresh()
        return True

    def double_click(self, pos: QPointF, event: QMouseEvent) -> bool:
        self.finish(closed=False)
        return True

    def key(self, event: QKeyEvent) -> bool:
        if event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
            self.finish(closed=False)
            return True
        if event.key() == Qt.Key.Key_Escape:
            self.cancel()
            return True
        return False

    def finish(self, closed: bool) -> None:
        nodes, self.nodes = self.nodes, []
        self._dragging = False
        self._cursor = None
        self.clear_preview()
        if len(nodes) < 2:
            return
        d = ops.bezier_path_d(nodes, closed)
        shape = PathShape(id=uuid.uuid4(), layer_id=self.ctx.layer_id(), d=d)
        self.ctx.editor.add_shapes([shape], "Draw path")
        self.ctx.scene.select_ids({shape.id})

    def cancel(self) -> None:
        self.nodes = []
        self._dragging = False
        self._cursor = None
        self.clear_preview()


# --------------------------------------------------------------------------- manager
class ToolManager:
    """Owns the tools, the Tools toolbar, and the Arrange/Edit commands of a main window."""

    def __init__(self, win: MainWindow) -> None:
        from kerf.gui.text_tool import TextTool

        self.win = win
        self.layer_id_override: str | None = None
        self.ctx = DrawContext(win.canvas.view, win.scene, win.editor, win.signals, self.layer_id)
        self.view = win.canvas.view
        self.view.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.tools: dict[str, Tool] = {}
        for tool in (
            SelectTool(self.ctx),
            RectTool(self.ctx),
            EllipseTool(self.ctx),
            PolygonTool(self.ctx, 5, None),
            PolygonTool(self.ctx, 5, 0.5),
            PathTool(self.ctx),
            TextTool(self.ctx),
        ):
            self.tools[tool.name] = tool
        self.current: Tool = self.tools["select"]
        self.actions: dict[str, QAction] = {}
        self._build_toolbar()
        self._build_menus()
        self.set_tool("select")

    # ---- state
    def layer_id(self) -> str:
        """The layer new shapes go on: the one chosen in the Layers panel, else the first."""
        layers = self.win.service.document.layers
        if self.layer_id_override and any(la.id == self.layer_id_override for la in layers):
            return self.layer_id_override
        return layers[0].id

    def set_active_layer(self, layer_id: str | None) -> None:
        self.layer_id_override = layer_id

    def set_tool(self, name: str) -> None:
        self.current.deactivate()
        self.current = self.tools[name]
        self.view.tool = self.current
        self.current.activate()
        act = self.actions.get(f"tool_{name}")
        if act is not None and not act.isChecked():
            act.setChecked(True)

    def selected_shapes(self) -> list[Shape]:
        ids = self.win.scene.selected_ids()
        return [s for s in self.win.service.document.shapes if s.id in ids]

    # ---- commands
    def mirror(self, axis: ops.Axis) -> None:
        self._update(ops.mirror_shapes(self.selected_shapes(), axis), f"Mirror {axis}")

    def align(self, how: ops.Align) -> None:
        sel = self.selected_shapes()
        if len(sel) >= 2:
            self._update(ops.align_shapes(sel, how), f"Align {how}")

    def distribute(self, axis: ops.Axis) -> None:
        self._update(ops.distribute_shapes(self.selected_shapes(), axis), f"Distribute {axis}")

    def group(self) -> None:
        sel = self.selected_shapes()
        if len(sel) >= 2:
            self._update(ops.group_shapes(sel, uuid.uuid4()), "Group")

    def ungroup(self) -> None:
        self._update(ops.group_shapes(self.selected_shapes(), None), "Ungroup")

    def delete_selected(self) -> None:
        ids = sorted(self.win.scene.selected_ids(), key=str)
        if ids:
            self.win.editor.remove_shapes(ids)

    def select_all(self) -> None:
        self.win.scene.select_ids({s.id for s in self.win.service.document.shapes})

    def _update(self, shapes: list[Shape], text: str) -> None:
        if shapes:
            self.win.editor.update_shapes(shapes, text)

    def import_file(self, path: Path, at: QPointF | None = None) -> None:
        """Import an SVG, DXF or image; with ``at`` the result's lower-left corner lands there."""
        win = self.win
        res = import_file(
            Path(path), win.service.document, win.service.assets, default_unit=win.signals.unit
        )
        shapes = list(res.shapes)
        if at is not None:
            box = ops.selection_rect(shapes)
            if box is not None:
                move = translate(at.x() - box.x0, at.y() - box.y0)
                shapes = [
                    s.model_copy(update={"transform": compose(move, s.transform)}) for s in shapes
                ]
        win.editor.add_layers_and_shapes(res.layers_created, shapes, "Import")
        win.scene.select_ids({s.id for s in shapes})

    def place_image_dialog(self) -> None:
        name, _ = QFileDialog.getOpenFileName(
            self.win,
            "Place image or import drawing",
            "",
            "Drawings and images (*.svg *.dxf *.png *.jpg *.jpeg *.bmp)",
        )
        if name:
            center = self.view.mapToScene(self.view.viewport().rect().center())
            self._guard(lambda: self.import_file(Path(name), center))

    def _guard(self, fn: Callable[[], None]) -> None:
        self.win._guard(fn)

    # ---- UI
    def _action(self, key: str, text: str, slot: Callable[[], None]) -> QAction:
        act = QAction(text, self.win)
        act.setObjectName(f"action_{key}")
        act.triggered.connect(lambda _c=False: slot())
        self.actions[key] = act
        return act

    def _build_toolbar(self) -> None:
        bar = QToolBar("Tools", self.win)
        bar.setObjectName("toolbar_tools")
        group = QActionGroup(self.win)
        for name, text in (
            ("select", "Select"),
            ("rect", "Rectangle"),
            ("ellipse", "Ellipse"),
            ("polygon", "Polygon"),
            ("star", "Star"),
            ("path", "Path (Bezier)"),
            ("text", "Text"),
        ):
            act = self._action(f"tool_{name}", text, partial(self.set_tool, name))
            act.setCheckable(True)
            group.addAction(act)
            bar.addAction(act)
        self.win.addToolBar(Qt.ToolBarArea.TopToolBarArea, bar)
        self.toolbar = bar

    def _build_menus(self) -> None:
        win = self.win
        edit = win.edit_menu
        edit.addSeparator()
        for key, text, slot in (
            ("select_all", "Select all", self.select_all),
            ("delete", "Delete", self.delete_selected),
            ("group", "Group", self.group),
            ("ungroup", "Ungroup", self.ungroup),
            ("place_image", "Place image or import drawing...", self.place_image_dialog),
        ):
            edit.addAction(self._action(key, text, slot))
        arrange = win.menuBar().addMenu("&Arrange")
        mirrors: tuple[tuple[ops.Axis, str], ...] = (
            ("h", "Mirror horizontally"),
            ("v", "Mirror vertically"),
        )
        for axis, text in mirrors:
            arrange.addAction(self._action(f"mirror_{axis}", text, partial(self.mirror, axis)))
        arrange.addSeparator()
        aligns: tuple[tuple[ops.Align, str], ...] = (
            ("left", "Align left"),
            ("hcenter", "Align centres horizontally"),
            ("right", "Align right"),
            ("top", "Align top"),
            ("vcenter", "Align centres vertically"),
            ("bottom", "Align bottom"),
        )
        for how, text in aligns:
            arrange.addAction(self._action(f"align_{how}", text, partial(self.align, how)))
        arrange.addSeparator()
        dists: tuple[tuple[ops.Axis, str], ...] = (
            ("h", "Distribute horizontally"),
            ("v", "Distribute vertically"),
        )
        for axis, text in dists:
            arrange.addAction(
                self._action(f"distribute_{axis}", text, partial(self.distribute, axis))
            )
        tools_menu = win.menuBar().addMenu("&Tools")
        from kerf.gui.material_dialog import run_material_dialog

        cmd = REGISTRY["materials"]
        act = win._bind("materials", lambda: self._guard(lambda: run_material_dialog(win)))
        act.setText(cmd.title)
        tools_menu.addAction(act)
        self.actions["materials"] = act
