"""GUI shell and canvas (Task 16): window, docks, bed/fixture, Y-up mapping, zoom, units, undo."""

from __future__ import annotations

from pathlib import Path

import numpy as np
import pytest
from PySide6.QtCore import QPoint, QPointF, Qt
from PySide6.QtTest import QTest
from pytestqt.qtbot import QtBot

from kerf.app.commands import REGISTRY
from kerf.app.context import AppContext
from kerf.core.config import AppPrefs
from kerf.core.document import (
    Document,
    EllipseShape,
    ImageShape,
    PathShape,
    PolygonShape,
    RectShape,
    TextShape,
)
from kerf.core.units import Unit
from kerf.gui.canvas import grid_step_mm, nice_step
from kerf.gui.items import ImageItem, ShapeItem
from kerf.gui.main_window import MainWindow
from kerf.qtbridge.fonts import available_families, outline_for
from kerf.qtbridge.images import gray_to_qimage, qimage_to_gray
from tests.support.appkit import make_ctx, simple_doc, write_project
from tests.support.projects import png_bytes, uid


def _window(qtbot: QtBot, tmp_path: Path, profile: str = "flat", **kw: object) -> MainWindow:
    ctx = make_ctx(tmp_path)
    ctx.config.save_prefs(AppPrefs(setup_profile=profile))
    win = MainWindow(ctx, **kw)  # type: ignore[arg-type]
    qtbot.addWidget(win)
    win.show()
    return win


def test_window_has_docks_and_menus(qtbot: QtBot, tmp_path: Path) -> None:
    win = _window(qtbot, tmp_path)
    for key in ("layers", "properties", "machine", "console", "camera"):
        assert win.findChild(type(win.docks[key]), f"dock_{key}") is win.docks[key]
    assert win.windowTitle().endswith("Kerf")
    for cid in ("project.new", "project.open", "project.save"):
        act = win.findChild(type(win.undo_action), f"action_{cid}")
        assert act is not None
        assert act.text() == REGISTRY[cid].title


def test_bed_and_fixture_outline(qtbot: QtBot, tmp_path: Path) -> None:
    flat = _window(qtbot, tmp_path)
    bed = flat.scene.bed_rect
    assert (bed.width(), bed.height()) == (flat.machine.bed_w_mm, flat.machine.bed_h_mm)
    assert flat.scene.fixture_rect is None
    honey = _window(qtbot, tmp_path / "h", "honeycomb")
    fx = honey.scene.fixture_rect
    assert fx is not None
    assert (fx.x(), fx.y(), fx.width(), fx.height()) == (10.0, 63.0, 380.0, 284.0)


def test_bed_is_painted(qtbot: QtBot, tmp_path: Path) -> None:
    win = _window(qtbot, tmp_path)
    win.canvas.view.fit_bed()
    img = win.canvas.view.viewport().grab().toImage()
    view = win.canvas.view
    inside = view.mapFromScene(QPointF(200, 205))
    outside = view.mapFromScene(QPointF(-30, -30))
    assert img.pixelColor(inside) != img.pixelColor(outside)


@pytest.mark.case("UI-01")
def test_y_axis_points_up(qtbot: QtBot, tmp_path: Path) -> None:
    view = _window(qtbot, tmp_path).canvas.view
    low, high = view.mapFromScene(QPointF(10, 10)), view.mapFromScene(QPointF(10, 60))
    assert high.y() < low.y()  # larger scene y is higher on screen
    assert view.mapFromScene(QPointF(60, 10)).x() > low.x()
    s = view.px_per_mm
    assert abs((low.y() - high.y()) - 50 * s) <= 1.5


def test_zoom_to_cursor_keeps_scene_point_fixed(qtbot: QtBot, tmp_path: Path) -> None:
    view = _window(qtbot, tmp_path).canvas.view
    view.fit_bed()
    for pos in (QPoint(120, 90), QPoint(400, 300)):
        before = view.mapToScene(pos)
        for factor in (1.25, 1.25, 0.8, 3.0):
            view.zoom_at(pos, factor)
            after = view.mapToScene(pos)
            tol = 1.5 / view.px_per_mm + 1e-9  # 1.5 px, minus float noise
            assert abs(after.x() - before.x()) <= tol
            assert abs(after.y() - before.y()) <= tol


def test_wheel_zooms_and_middle_drag_pans(qtbot: QtBot, tmp_path: Path) -> None:
    view = _window(qtbot, tmp_path).canvas.view
    vp = view.viewport()
    s0 = view.px_per_mm
    pos = QPoint(200, 150)
    anchor = view.mapToScene(pos)
    QTest.mouseMove(vp, pos)
    from PySide6.QtCore import QPointF as P
    from PySide6.QtGui import QWheelEvent

    ev = QWheelEvent(
        P(pos), P(vp.mapToGlobal(pos)), QPoint(0, 0), QPoint(0, 120),
        Qt.MouseButton.NoButton, Qt.KeyboardModifier.NoModifier,
        Qt.ScrollPhase.NoScrollPhase, False,
    )  # fmt: skip
    view.wheelEvent(ev)
    assert view.px_per_mm > s0
    assert abs(view.mapToScene(pos).x() - anchor.x()) <= 1.5 / view.px_per_mm
    center = view.mapToScene(QPoint(100, 100))
    view.pan_by(40, 25)  # content moves right/down on screen
    moved = view.mapToScene(QPoint(100, 100))
    assert moved.x() < center.x()
    assert moved.y() > center.y()  # Y flipped: content moved down means scene y rises


@pytest.mark.case("UI-02")
def test_unit_switch_updates_rulers_grid_and_readout_not_model(
    qtbot: QtBot, tmp_path: Path
) -> None:
    win = _window(qtbot, tmp_path)
    model = win.service.document
    view = win.canvas.view
    view.fit_bed()
    mm_ticks = win.canvas.top_ruler.ticks()
    mm_step = grid_step_mm(view.px_per_mm, win.signals.unit)
    win.canvas._refresh_rulers()
    win.canvas.view.cursor_moved.emit(QPointF(25.4, 50.8))
    assert "25.40 mm" in win.cursor_label.text()
    assert win.unit_label.text() == "Units: mm"

    win.set_display_unit(Unit.IN)
    assert win.ctx.prefs().display_unit == "in"
    assert win.unit_label.text() == "Units: in"
    win.canvas.view.cursor_moved.emit(QPointF(25.4, 50.8))
    assert "1.000 in" in win.cursor_label.text()
    assert "2.000 in" in win.cursor_label.text()
    in_ticks = win.canvas.top_ruler.ticks()
    assert [lbl for _, lbl in in_ticks] != [lbl for _, lbl in mm_ticks]
    # every inch tick sits on a whole multiple of the inch step
    step_in = grid_step_mm(view.px_per_mm, Unit.IN, 48.0) / 25.4
    assert all(abs(mm / 25.4 / step_in - round(mm / 25.4 / step_in)) < 1e-6 for mm, _ in in_ticks)
    assert grid_step_mm(view.px_per_mm, Unit.IN) != mm_step
    win.canvas.view.viewport().grab()  # painting with the in grid does not raise
    assert win.service.document is model

    win.set_display_unit(Unit.MM)
    assert win.unit_label.text() == "Units: mm"
    assert win.service.document is model


def test_nice_steps() -> None:
    assert nice_step(0.7) == 1
    assert nice_step(1.1) == 2
    assert nice_step(2.1) == 5
    assert nice_step(5.1) == pytest.approx(10)
    assert nice_step(0.03) == pytest.approx(0.05)
    with pytest.raises(ValueError, match="positive"):
        nice_step(0)
    # grid never gets denser than the minimum on-screen spacing
    for ppm in (0.1, 1, 7, 90):
        for unit in Unit:
            assert grid_step_mm(ppm, unit) * ppm >= 12 - 1e-6


def _shapes() -> list[RectShape | EllipseShape | PolygonShape | PathShape | TextShape | ImageShape]:
    return [
        RectShape(id=uid(11), layer_id="L1", w=20, h=10, transform=(1, 0, 0, 1, 30, 40)),
        EllipseShape(id=uid(12), layer_id="L1", rx=8, ry=4, transform=(1, 0, 0, 1, 80, 40)),
        PolygonShape(id=uid(13), layer_id="L1", sides=5, radius=9),
        PathShape(id=uid(14), layer_id="L1", d="M0 0 L10 0 L10 10 Z"),
        TextShape(
            id=uid(15), layer_id="L1", text="A", font_family="x", font_style="",
            size_mm=5, align="left", outline_d="M0 0 L4 0 L4 5 Z",
        ),
    ]  # fmt: skip


def test_items_for_every_shape_kind_with_layer_colour(qtbot: QtBot, tmp_path: Path) -> None:
    win = _window(qtbot, tmp_path)
    sha = win.service.assets.put(png_bytes((8, 4)))
    img = ImageShape(id=uid(16), layer_id="L1", asset=sha, w_mm=40, h_mm=20,
                     transform=(1, 0, 0, 1, 100, 100))  # fmt: skip
    win.editor.add_shapes([*_shapes(), img])
    items = win.scene.items_by_id
    assert len(items) == 6
    for sid in (11, 12, 13, 14, 15):
        item = items[uid(sid)]
        assert isinstance(item, ShapeItem)
        assert item.pen().color().name() == "#e03c3c"
        assert item.pen().isCosmetic()
    r = items[uid(11)].sceneBoundingRect()
    assert (r.left(), r.top(), r.right(), r.bottom()) == pytest.approx((30, 40, 50, 50))
    ii = items[uid(16)]
    assert isinstance(ii, ImageItem)
    box = ii.sceneBoundingRect()
    edges = (box.left(), box.top(), box.right(), box.bottom())
    assert edges == pytest.approx((100, 100, 140, 120), abs=3.0)
    # recolour through the layer command updates the pens
    layer = win.service.document.layers[0]
    win.editor.set_layers([layer.model_copy(update={"color": "#00ff00"})])
    assert items[uid(11)].pen().color().name() == "#00ff00"


def test_image_item_missing_asset_does_not_crash(qtbot: QtBot, tmp_path: Path) -> None:
    win = _window(qtbot, tmp_path)
    bad = ImageShape(id=uid(20), layer_id="L1", asset="0" * 64, w_mm=10, h_mm=5)
    win.service.add_shapes([bad])
    assert isinstance(win.scene.items_by_id[uid(20)], ImageItem)


@pytest.mark.case("UI-01")
def test_undo_redo_restores_model_exactly(qtbot: QtBot, tmp_path: Path) -> None:
    win = _window(qtbot, tmp_path, doc=simple_doc())
    ed, svc = win.editor, win.service
    states: list[Document] = [svc.document]

    ed.add_shapes(_shapes())
    states.append(svc.document)
    assert len(svc.document.shapes) == 6
    assert len(win.scene.items_by_id) == 6

    ed.move_shapes([uid(1), uid(11)], 5.5, -2.0)
    states.append(svc.document)
    moved = {s.id: s for s in svc.document.shapes}
    assert moved[uid(11)].transform == (1, 0, 0, 1, 35.5, 38.0)
    r = win.scene.items_by_id[uid(11)].sceneBoundingRect()
    assert (r.left(), r.top()) == pytest.approx((35.5, 38.0))

    ed.remove_shapes([uid(12), uid(13)])
    states.append(svc.document)
    assert len(win.scene.items_by_id) == 4

    for expected in reversed(states[:-1]):
        win.undo_stack.undo()
        assert svc.document == expected
        assert set(win.scene.items_by_id) == {s.id for s in expected.shapes}
    assert svc.document == states[0]
    for expected in states[1:]:
        win.undo_stack.redo()
        assert svc.document == expected
        assert set(win.scene.items_by_id) == {s.id for s in expected.shapes}
    # the moved rect is drawn at its redone position
    r = win.scene.items_by_id[uid(11)].sceneBoundingRect()
    assert (r.left(), r.top()) == pytest.approx((35.5, 38.0))


def test_locked_shapes_do_not_move(qtbot: QtBot, tmp_path: Path) -> None:
    win = _window(qtbot, tmp_path, doc=simple_doc())
    locked = RectShape(id=uid(30), layer_id="L1", w=5, h=5, locked=True)
    win.editor.add_shapes([locked])
    win.editor.move_shapes([uid(30)], 10, 10)
    assert (
        next(s for s in win.service.document.shapes if s.id == uid(30)).transform
        == locked.transform
    )


def test_open_and_save_project_via_window(qtbot: QtBot, tmp_path: Path) -> None:
    win = _window(qtbot, tmp_path)
    path = write_project(tmp_path / "in.kerf")
    win.editor.add_shapes([RectShape(id=uid(40), layer_id="L1", w=1, h=1)])
    assert win.isWindowModified()
    win.open_project(path)
    assert win.service.document.name == "demo"
    assert not win.undo_stack.canUndo()
    assert not win.isWindowModified()
    assert set(win.scene.items_by_id) == {uid(1)}
    assert win.windowTitle().startswith("in.kerf")

    win.editor.move_shapes([uid(1)], 1, 1)
    assert win.isWindowModified()
    out = tmp_path / "out.kerf"
    win.save_project_to(out)
    assert not win.isWindowModified()
    other = _window(qtbot, tmp_path / "w2")
    other.open_project(out)
    assert other.service.document == win.service.document

    win.new_project()
    assert win.service.document.name == "Untitled"
    assert win.scene.items_by_id == {}


def test_gui_entry_point_registered() -> None:
    text = (Path(__file__).resolve().parents[2] / "pyproject.toml").read_text()
    assert 'kerf-gui = "kerf.gui.app:main"' in text


def test_ctx_unit_default_respected(qtbot: QtBot, tmp_path: Path) -> None:
    ctx: AppContext = make_ctx(tmp_path)
    ctx.config.save_prefs(AppPrefs(display_unit="in"))
    win = MainWindow(ctx)
    qtbot.addWidget(win)
    assert win.signals.unit is Unit.IN
    assert win.unit_actions[Unit.IN].isChecked()


# ------------------------------------------------------------------ qtbridge


def test_image_roundtrip_gray(qtbot: QtBot) -> None:
    rng = np.random.default_rng(1)
    for shape in ((7, 5), (1, 1), (3, 64), (31, 13)):  # odd widths exercise row padding
        arr = rng.integers(0, 256, shape, dtype=np.uint8)
        back = qimage_to_gray(gray_to_qimage(arr))
        assert back.dtype == np.uint8
        np.testing.assert_array_equal(back, arr)
    with pytest.raises(ValueError, match="2-D uint8"):
        gray_to_qimage(np.zeros((2, 2, 3), dtype=np.uint8))


def test_outline_for_text(qtbot: QtBot) -> None:
    families = available_families()
    if not families:
        pytest.skip("no fonts available to the offscreen platform")
    d = outline_for("HI", families[0], "", 10.0, "left")
    if not d:
        pytest.skip("font produced no glyph outlines offscreen")
    from kerf.core.geometry import bounds, flatten_path

    polys = flatten_path(d)
    box = bounds(polys)
    assert box is not None
    assert 0 < box.height <= 14  # cap height is within the 10 mm em
    assert box.y1 > 0  # Y up: glyphs sit above the baseline
    centered = bounds(flatten_path(outline_for("HI", families[0], "", 10.0, "center")))
    right = bounds(flatten_path(outline_for("HI", families[0], "", 10.0, "right")))
    assert centered is not None
    assert right is not None
    assert right.x1 <= box.x0 + 0.5
    assert centered.x0 < 0 < centered.x1
    assert outline_for("   ", families[0], "", 10.0) == ""
    with pytest.raises(ValueError, match="positive"):
        outline_for("x", families[0], "", 0)
