"""QGraphicsItems for document shapes. Scene units are mm, Y up (machine frame).

Vector shapes are flattened with ``kerf.plan.shapes`` (the same geometry the planner uses), so
what is drawn is what is cut. Pens are cosmetic: one device pixel wide at any zoom.
"""

from __future__ import annotations

from uuid import UUID

from PySide6.QtCore import QPointF, Qt
from PySide6.QtGui import QColor, QPainterPath, QPen, QPixmap, QTransform
from PySide6.QtWidgets import QGraphicsItem, QGraphicsPathItem, QGraphicsPixmapItem

from kerf.core.assets import AssetStore
from kerf.core.document import ImageShape, Shape
from kerf.core.errors import AssetError
from kerf.plan.shapes import shape_to_polylines
from kerf.qtbridge.images import gray_to_qimage

DISPLAY_TOL_MM = 0.05  # flattening tolerance for the screen; cutting uses the planner's own

type ShapeGraphicsItem = ShapeItem | ImageItem


def cosmetic_pen(color: str, dashed: bool = False) -> QPen:
    pen = QPen(QColor(color))
    pen.setWidth(0)
    pen.setCosmetic(True)
    if dashed:
        pen.setStyle(Qt.PenStyle.DashLine)
    return pen


def shape_path(shape: Shape) -> QPainterPath:
    """The shape's outline in scene (machine-frame) coordinates."""
    path = QPainterPath()
    for poly in shape_to_polylines(shape, DISPLAY_TOL_MM):
        if not poly.pts:
            continue
        path.moveTo(poly.pts[0].x, poly.pts[0].y)
        for p in poly.pts[1:]:
            path.lineTo(p.x, p.y)
        if poly.closed:
            path.closeSubpath()
    return path


def _flags(item: QGraphicsItem, shape: Shape) -> None:
    item.setData(0, str(shape.id))
    if not shape.locked:
        item.setFlag(QGraphicsItem.GraphicsItemFlag.ItemIsSelectable, True)


class ShapeItem(QGraphicsPathItem):
    """Rect, ellipse, polygon, path and text shapes: an outline in the layer colour."""

    def __init__(self, shape: Shape, color: str) -> None:
        super().__init__(shape_path(shape))
        self.model: Shape = shape
        self.shape_id: UUID = shape.id
        self.setPen(cosmetic_pen(color))
        _flags(self, shape)

    def set_color(self, color: str) -> None:
        self.setPen(cosmetic_pen(color))


class ImageItem(QGraphicsPixmapItem):
    """A raster image: pixels from the AssetStore, placed in its w x h mm box (Y up)."""

    def __init__(self, shape: ImageShape, color: str, assets: AssetStore) -> None:
        super().__init__()
        self.model: Shape = shape
        self.shape_id: UUID = shape.id
        self._missing = False
        self.setTransformationMode(Qt.TransformationMode.SmoothTransformation)
        try:
            img = gray_to_qimage(assets.read(shape.asset))
        except (
            AssetError,
            KeyError,
        ):  # missing or undecodable asset: show an empty box, never crash
            self._missing = True
            self._frame = QGraphicsPathItem(self)
            box = QPainterPath()
            box.addRect(0, 0, shape.w_mm, shape.h_mm)
            box.moveTo(0, 0)
            box.lineTo(shape.w_mm, shape.h_mm)
            self._frame.setPath(box)
            self._frame.setPen(cosmetic_pen(color, dashed=True))
        else:
            self.setPixmap(QPixmap.fromImage(img))
            # pixel (c, r) -> (c * w/pw, h - r * h/ph): row 0 is the top edge, which is y = h
            sx, sy = shape.w_mm / img.width(), shape.h_mm / img.height()
            self.setTransform(QTransform(sx, 0, 0, -sy, 0, shape.h_mm) * _affine(shape.transform))
        if self._missing:
            self.setTransform(_affine(shape.transform))
        _flags(self, shape)

    def set_color(self, color: str) -> None:
        if self._missing:
            self._frame.setPen(cosmetic_pen(color, dashed=True))


def _affine(t: tuple[float, float, float, float, float, float]) -> QTransform:
    a, b, c, d, e, f = t  # x' = a x + c y + e ; y' = b x + d y + f
    return QTransform(a, b, c, d, e, f)


def build_item(shape: Shape, color: str, assets: AssetStore) -> ShapeGraphicsItem:
    if isinstance(shape, ImageShape):
        return ImageItem(shape, color, assets)
    return ShapeItem(shape, color)


def scene_point(item: QGraphicsItem) -> QPointF:
    return item.sceneBoundingRect().center()
