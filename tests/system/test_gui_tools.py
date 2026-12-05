"""GUI tools, properties, layers, presets and material picker (Task 17)."""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest
from PySide6.QtCore import QPoint, QPointF, Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QCheckBox, QComboBox, QDoubleSpinBox, QLineEdit, QMenu, QSpinBox
from pytestqt.qtbot import QtBot

from kerf.app import edit_ops as ops
from kerf.app.services import JobOptions, emit_lines, plan_and_transform
from kerf.core.config import AppPrefs
from kerf.core.document import (
    Document,
    EllipseShape,
    PathShape,
    PolygonShape,
    RectShape,
    Shape,
    TextShape,
)
from kerf.core.geometry import flatten_path
from kerf.core.project import load_project
from kerf.core.units import Unit
from kerf.gui.main_window import MainWindow
from kerf.gui.material_dialog import MaterialDialog
from kerf.gui.properties import LengthEdit
from kerf.gui.text_tool import retext
from kerf.qtbridge.fonts import available_families, outline_for
from tests.support.appkit import make_ctx, simple_doc
from tests.support.projects import uid

LEFT = Qt.MouseButton.LeftButton


def _window(qtbot: QtBot, tmp_path: Path, doc: Document | None = None) -> MainWindow:
    ctx = make_ctx(tmp_path)
    ctx.config.save_prefs(AppPrefs(setup_profile="flat"))
    win = MainWindow(ctx, doc)
    qtbot.addWidget(win)
    win.show()
    win.canvas.view.fit_bed()
    return win


def _px(win: MainWindow, x: float, y: float) -> QPoint:
    return win.canvas.view.mapFromScene(QPointF(x, y))


def _drag(win: MainWindow, a: tuple[float, float], b: tuple[float, float]) -> None:
    vp = win.canvas.view.viewport()
    QTest.mousePress(vp, LEFT, Qt.KeyboardModifier.NoModifier, _px(win, *a))
    mid = ((a[0] + b[0]) / 2, (a[1] + b[1]) / 2)
    QTest.mouseMove(vp, _px(win, *mid))
    QTest.mouseMove(vp, _px(win, *b))
    QTest.mouseRelease(vp, LEFT, Qt.KeyboardModifier.NoModifier, _px(win, *b))


def _click(
    win: MainWindow, x: float, y: float, mods: Qt.KeyboardModifier = Qt.KeyboardModifier.NoModifier
) -> None:
    QTest.mouseClick(win.canvas.view.viewport(), LEFT, mods, _px(win, x, y))


def _tol(win: MainWindow) -> float:
    return 2.0 / win.canvas.view.px_per_mm


def _shapes(win: MainWindow) -> list[Shape]:
    return list(win.service.document.shapes)


def _new(win: MainWindow, before: list[Shape]) -> Shape:
    old = {s.id for s in before}
    fresh = [s for s in _shapes(win) if s.id not in old]
    assert len(fresh) == 1
    return fresh[0]


def _box(s: Shape) -> tuple[float, float, float, float]:
    r = ops.shape_rect(s)
    assert r is not None
    return (r.x0, r.y0, r.x1, r.y1)


# ------------------------------------------------------------------ UI-01 draw tools
@pytest.mark.case("UI-01")
def test_draw_each_primitive_then_undo_redo_restores_model_exactly(
    qtbot: QtBot, tmp_path: Path
) -> None:
    win = _window(qtbot, tmp_path)
    svc = win.service
    tol = _tol(win)
    states: list[Document] = [svc.document]

    win.tools.set_tool("rect")
    _drag(win, (40, 40), (100, 90))
    rect = _shapes(win)[-1]
    assert isinstance(rect, RectShape)
    assert _box(rect) == pytest.approx((40, 40, 100, 90), abs=tol)
    states.append(svc.document)

    win.tools.set_tool("ellipse")
    _drag(win, (120, 40), (180, 80))
    ell = _shapes(win)[-1]
    assert isinstance(ell, EllipseShape)
    assert _box(ell) == pytest.approx((120, 40, 180, 80), abs=tol)
    states.append(svc.document)

    win.tools.set_tool("polygon")
    _drag(win, (230, 70), (250, 70))
    poly = _shapes(win)[-1]
    assert isinstance(poly, PolygonShape)
    assert poly.sides == 5
    assert poly.star_inner_ratio is None
    assert poly.radius == pytest.approx(20, abs=tol)
    states.append(svc.document)

    win.tools.set_tool("star")
    _drag(win, (300, 70), (320, 70))
    star = _shapes(win)[-1]
    assert isinstance(star, PolygonShape)
    assert star.star_inner_ratio == 0.5
    states.append(svc.document)

    win.tools.set_tool("path")
    for pt in ((40, 150), (100, 150), (100, 200)):
        _click(win, *pt)
    QTest.keyClick(win.canvas.view, Qt.Key.Key_Return)
    path = _shapes(win)[-1]
    assert isinstance(path, PathShape)
    assert _box(path) == pytest.approx((40, 150, 100, 200), abs=tol)
    states.append(svc.document)

    assert len(win.scene.items_by_id) == 5
    for expected in reversed(states[:-1]):
        win.undo_stack.undo()
        assert svc.document == expected
        assert set(win.scene.items_by_id) == {s.id for s in expected.shapes}
    for expected in states[1:]:
        win.undo_stack.redo()
        assert svc.document == expected
        assert set(win.scene.items_by_id) == {s.id for s in expected.shapes}


def test_new_shapes_go_on_the_layer_chosen_in_the_layers_panel(
    qtbot: QtBot, tmp_path: Path
) -> None:
    win = _window(qtbot, tmp_path)
    win.layers_panel.add_layer()
    second = win.layers_panel.current_layer()
    assert second is not None
    win.tools.set_tool("rect")
    _drag(win, (10, 10), (50, 50))
    assert _shapes(win)[-1].layer_id == second.id
    win.layers_panel.select_layer("L1")
    _drag(win, (60, 10), (90, 50))
    assert _shapes(win)[-1].layer_id == "L1"


def test_degenerate_drag_draws_nothing(qtbot: QtBot, tmp_path: Path) -> None:
    win = _window(qtbot, tmp_path)
    win.tools.set_tool("rect")
    _click(win, 50, 50)
    _drag(win, (50, 50), (50, 90))
    assert _shapes(win) == []
    assert not win.undo_stack.canUndo()


def test_escape_cancels_a_path_in_progress(qtbot: QtBot, tmp_path: Path) -> None:
    win = _window(qtbot, tmp_path)
    win.tools.set_tool("path")
    _click(win, 40, 40)
    _click(win, 80, 40)
    QTest.keyClick(win.canvas.view, Qt.Key.Key_Escape)
    QTest.keyClick(win.canvas.view, Qt.Key.Key_Return)
    assert _shapes(win) == []
    assert all(it.scene() is win.scene for it in win.scene.items_by_id.values())
    left = [it for it in win.scene.items() if it is not win.scene.background_item]
    assert left == []  # the rubber-band overlay is gone too (the camera overlay stays)


# ------------------------------------------------------------------ select / move
@pytest.mark.case("UI-01")
def test_select_click_drag_move_rubber_band_and_delete(qtbot: QtBot, tmp_path: Path) -> None:
    doc = simple_doc(x=50.0)  # one 20x10 rect at (50, 50)
    win = _window(qtbot, tmp_path, doc)
    win.editor.add_shapes(
        [RectShape(id=uid(2), layer_id="L1", w=20, h=10, transform=(1, 0, 0, 1, 150, 50))]
    )
    before = win.service.document
    win.tools.set_tool("select")

    _click(win, 60, 55)  # inside the first rect
    assert win.scene.selected_ids() == {uid(1)}
    _click(win, 160, 55, Qt.KeyboardModifier.ShiftModifier)
    assert win.scene.selected_ids() == {uid(1), uid(2)}
    _click(win, 300, 300)  # empty space clears
    assert win.scene.selected_ids() == set()

    _drag(win, (60, 55), (90, 75))  # move the first rect by (30, 20)
    moved = {s.id: s for s in _shapes(win)}
    assert moved[uid(1)].transform[4:] == pytest.approx((80, 70), abs=_tol(win))
    assert moved[uid(2)].transform == (1, 0, 0, 1, 150, 50)
    assert win.scene.items_by_id[uid(1)].pos() == QPointF(0, 0)
    win.undo_stack.undo()
    assert win.service.document.shapes[0] == before.shapes[0]

    _drag(win, (20, 20), (200, 120))  # rubber band over both
    assert win.scene.selected_ids() == {uid(1), uid(2)}
    QTest.keyClick(win.canvas.view, Qt.Key.Key_Delete)
    assert _shapes(win) == []
    win.undo_stack.undo()
    assert {s.id for s in _shapes(win)} == {uid(1), uid(2)}


def test_locked_shape_cannot_be_picked(qtbot: QtBot, tmp_path: Path) -> None:
    win = _window(qtbot, tmp_path)
    win.editor.add_shapes(
        [
            RectShape(
                id=uid(2), layer_id="L1", w=20, h=10, locked=True, transform=(1, 0, 0, 1, 50, 50)
            )
        ]
    )
    win.tools.set_tool("select")
    _click(win, 60, 55)
    assert win.scene.selected_ids() == set()


# ------------------------------------------------------------------ UI-09 Bezier tool
@pytest.mark.case("UI-09")
def test_bezier_tool_drag_makes_smooth_nodes_and_click_makes_corners(
    qtbot: QtBot, tmp_path: Path
) -> None:
    win = _window(qtbot, tmp_path)
    before = win.service.document
    win.tools.set_tool("path")
    _drag(win, (40, 100), (60, 130))  # smooth node with its handle dragged up-right
    _drag(win, (140, 100), (160, 70))  # a second smooth node
    _click(win, 200, 160)  # a corner
    QTest.keyClick(win.canvas.view, Qt.Key.Key_Return)
    path = _shapes(win)[-1]
    assert isinstance(path, PathShape)
    assert path.d.count("C") == 2  # two curves, one for each handled node
    polys = flatten_path(path.d)
    assert len(polys) == 1
    assert not polys[0].closed
    ys = [p.y for p in polys[0].pts]
    assert max(ys) > 110  # the curve bulges above the straight chord between the anchors
    assert win.scene.selected_ids() == {path.id}
    win.undo_stack.undo()
    assert win.service.document == before
    win.undo_stack.redo()
    assert win.service.document.shapes[-1] == path


@pytest.mark.case("UI-09")
def test_bezier_clicking_the_first_node_closes_the_path(qtbot: QtBot, tmp_path: Path) -> None:
    win = _window(qtbot, tmp_path)
    win.tools.set_tool("path")
    for pt in ((50, 50), (150, 50), (100, 130)):
        _click(win, *pt)
    _click(win, 50, 50)  # back on the first node
    path = _shapes(win)[-1]
    assert isinstance(path, PathShape)
    assert path.d.endswith("Z")
    assert flatten_path(path.d)[0].closed


@pytest.mark.case("UI-09")
def test_bezier_double_click_finishes_an_open_path(qtbot: QtBot, tmp_path: Path) -> None:
    win = _window(qtbot, tmp_path)
    win.tools.set_tool("path")
    _click(win, 50, 50)
    _click(win, 150, 50)
    QTest.mouseDClick(
        win.canvas.view.viewport(), LEFT, Qt.KeyboardModifier.NoModifier, _px(win, 150, 120)
    )
    path = _shapes(win)[-1]
    assert isinstance(path, PathShape)
    assert "Z" not in path.d


# ------------------------------------------------------------------ UI-08 arrange
def _three(win: MainWindow) -> None:
    win.editor.add_shapes(
        [
            RectShape(id=uid(1), layer_id="L1", w=10, h=10, transform=(1, 0, 0, 1, 20, 20)),
            RectShape(id=uid(2), layer_id="L1", w=20, h=10, transform=(1, 0, 0, 1, 50, 60)),
            RectShape(id=uid(3), layer_id="L1", w=10, h=30, transform=(1, 0, 0, 1, 150, 100)),
        ]
    )


def _by_id(win: MainWindow) -> dict[object, Shape]:
    return {s.id: s for s in _shapes(win)}


@pytest.mark.case("UI-08")
def test_mirror_selection_horizontally_and_vertically(qtbot: QtBot, tmp_path: Path) -> None:
    win = _window(qtbot, tmp_path)
    _three(win)
    win.tools.select_all()
    start = win.service.document
    win.tools.mirror("h")
    s = _by_id(win)
    # selection spans x 20..160, so x -> 180 - x
    assert _box(s[uid(1)]) == pytest.approx((150, 20, 160, 30))
    assert _box(s[uid(3)]) == pytest.approx((20, 100, 30, 130))
    assert win.scene.selected_ids() == {uid(1), uid(2), uid(3)}  # selection survives the edit
    win.tools.mirror("v")  # spans y 20..130, so y -> 150 - y
    assert _box(_by_id(win)[uid(1)]) == pytest.approx((150, 120, 160, 130))
    win.undo_stack.undo()
    win.undo_stack.undo()
    assert win.service.document == start


@pytest.mark.case("UI-08")
def test_align_and_distribute_selection(qtbot: QtBot, tmp_path: Path) -> None:
    win = _window(qtbot, tmp_path)
    _three(win)
    win.tools.select_all()
    start = win.service.document
    win.tools.align("left")
    assert {_box(s)[0] for s in _shapes(win)} == {20.0}
    win.tools.align("bottom")
    assert {_box(s)[1] for s in _shapes(win)} == {20.0}
    win.undo_stack.undo()
    win.undo_stack.undo()
    assert win.service.document == start

    win.tools.distribute("h")  # boxes 20..30, 50..70, 150..160 -> equal gaps of 50
    s = _by_id(win)
    assert _box(s[uid(2)])[0] == pytest.approx(80)
    win.undo_stack.undo()
    assert win.service.document == start
    win.tools.distribute("v")  # y boxes 20..30, 60..70, 100..130: gaps already equal (30)
    assert win.service.document == start


@pytest.mark.case("UI-08")
def test_group_selects_and_moves_together_and_ungroup_releases(
    qtbot: QtBot, tmp_path: Path
) -> None:
    win = _window(qtbot, tmp_path)
    _three(win)
    win.tools.set_tool("select")
    win.tools.select_all()
    win.scene.select_ids({uid(1), uid(2)})
    win.tools.group()
    gids = {s.group_id for s in _shapes(win) if s.id in (uid(1), uid(2))}
    assert len(gids) == 1
    assert None not in gids
    assert _by_id(win)[uid(3)].group_id is None

    win.scene.select_ids(set())
    _click(win, 25, 25)  # clicking one member selects the whole group
    assert win.scene.selected_ids() == {uid(1), uid(2)}
    _drag(win, (25, 25), (35, 45))  # drag moves both by (10, 20)
    s = _by_id(win)
    assert _box(s[uid(1)])[:2] == pytest.approx((30, 40), abs=_tol(win))
    assert _box(s[uid(2)])[:2] == pytest.approx((60, 80), abs=_tol(win))
    assert _box(s[uid(3)])[:2] == (150, 100)

    win.tools.ungroup()
    assert {s.group_id for s in _shapes(win)} == {None}
    win.undo_stack.undo()
    assert len({s.group_id for s in _shapes(win)} - {None}) == 1


def test_arrange_commands_ignore_too_small_selections(qtbot: QtBot, tmp_path: Path) -> None:
    win = _window(qtbot, tmp_path)
    _three(win)
    win.scene.select_ids({uid(1)})
    depth = win.undo_stack.count()
    win.tools.align("left")
    win.tools.group()
    win.tools.distribute("h")
    assert win.undo_stack.count() == depth


# ------------------------------------------------------------------ properties
def _field(win: MainWindow, key: str) -> LengthEdit:
    w = win.properties_panel.fields[key]
    assert isinstance(w, LengthEdit)
    return w


def _enter(w: QLineEdit, text: str) -> None:
    w.setText(text)
    w.editingFinished.emit()


def _rect_selected(win: MainWindow) -> None:
    win.scene.select_ids({uid(1)})


def test_properties_panel_follows_selection(qtbot: QtBot, tmp_path: Path) -> None:
    win = _window(qtbot, tmp_path, simple_doc())
    panel = win.properties_panel
    assert panel.fields == {}
    _rect_selected(win)
    assert {"x", "y", "w", "h", "corner_radius", "layer", "locked"} <= set(panel.fields)
    assert _field(win, "w").text() == "20.00 mm"
    assert _field(win, "x").text() == "50.00 mm"
    win.scene.select_ids(set())
    assert panel.fields == {}


@pytest.mark.case("UI-01")
def test_property_entry_accepts_unit_strings_and_is_undoable(qtbot: QtBot, tmp_path: Path) -> None:
    win = _window(qtbot, tmp_path, simple_doc())
    before = win.service.document
    _rect_selected(win)
    _enter(_field(win, "w"), "1in")
    rect = _shapes(win)[0]
    assert isinstance(rect, RectShape)
    assert rect.w == pytest.approx(25.4)
    assert _field(win, "w").text() == "25.40 mm"
    assert win.scene.selected_ids() == {uid(1)}  # still selected after the edit
    _enter(_field(win, "h"), "3/8 in")
    assert _shapes(win)[0].h == pytest.approx(9.525)  # type: ignore[attr-defined]
    _enter(_field(win, "corner_radius"), "2")  # bare number: display unit (mm)
    assert _shapes(win)[0].corner_radius == pytest.approx(2)  # type: ignore[attr-defined]
    for _ in range(3):
        win.undo_stack.undo()
    assert win.service.document == before


@pytest.mark.case("UI-01")
def test_property_entry_rejects_bad_text_and_values_the_model_refuses(
    qtbot: QtBot, tmp_path: Path
) -> None:
    win = _window(qtbot, tmp_path, simple_doc())
    _rect_selected(win)
    before = win.service.document
    w = _field(win, "w")
    _enter(w, "twelve")
    assert win.service.document == before
    assert w.text() == "20.00 mm"
    assert w.toolTip()  # says why
    _enter(w, "-5")  # parses, but a negative width is not a rectangle
    assert win.service.document == before
    assert w.text() == "20.00 mm"
    assert not win.undo_stack.canUndo()


@pytest.mark.case("UI-02")
def test_property_fields_switch_with_display_unit_and_model_is_untouched(
    qtbot: QtBot, tmp_path: Path
) -> None:
    win = _window(qtbot, tmp_path, simple_doc())
    _rect_selected(win)
    model = win.service.document
    assert _field(win, "w").text() == "20.00 mm"
    win.set_display_unit(Unit.IN)
    assert _field(win, "w").text() == "0.787 in"
    assert _field(win, "x").text() == "1.969 in"
    assert win.service.document == model
    _enter(_field(win, "w"), "2")  # a bare number is in the display unit now
    assert _shapes(win)[0].w == pytest.approx(50.8)  # type: ignore[attr-defined]
    _enter(_field(win, "h"), "12.7mm")  # an explicit suffix wins
    assert _shapes(win)[0].h == pytest.approx(12.7)  # type: ignore[attr-defined]
    win.set_display_unit(Unit.MM)
    assert _field(win, "w").text() == "50.80 mm"
    assert _field(win, "h").text() == "12.70 mm"


def test_position_fields_move_the_shape(qtbot: QtBot, tmp_path: Path) -> None:
    win = _window(qtbot, tmp_path, simple_doc())
    _rect_selected(win)
    _enter(_field(win, "x"), "1in")
    _enter(_field(win, "y"), "10")
    assert _box(_shapes(win)[0]) == pytest.approx((25.4, 10, 45.4, 20))
    win.undo_stack.undo()
    assert _box(_shapes(win)[0]) == pytest.approx((25.4, 50, 45.4, 60))


def test_ellipse_polygon_and_layer_fields(qtbot: QtBot, tmp_path: Path) -> None:
    win = _window(qtbot, tmp_path)
    win.layers_panel.add_layer()
    win.editor.add_shapes(
        [
            EllipseShape(id=uid(1), layer_id="L1", rx=5, ry=4),
            PolygonShape(id=uid(2), layer_id="L1", sides=5, radius=10),
        ]
    )
    win.scene.select_ids({uid(1)})
    _enter(_field(win, "rx"), "6")
    assert _shapes(win)[0].rx == 6  # type: ignore[attr-defined]

    win.scene.select_ids({uid(2)})
    sides = win.properties_panel.fields["sides"]
    ratio = win.properties_panel.fields["star_inner_ratio"]
    assert isinstance(sides, QSpinBox)
    assert isinstance(ratio, QDoubleSpinBox)
    sides.setValue(8)
    sides.editingFinished.emit()
    ratio.setValue(0.4)
    ratio.editingFinished.emit()
    poly = _shapes(win)[1]
    assert isinstance(poly, PolygonShape)
    assert (poly.sides, poly.star_inner_ratio) == (8, 0.4)
    ratio.setValue(0.0)
    ratio.editingFinished.emit()
    assert _shapes(win)[1].star_inner_ratio is None  # type: ignore[attr-defined]

    layer = win.properties_panel.fields["layer"]
    assert isinstance(layer, QComboBox)
    layer.setCurrentIndex(layer.findData("L2"))
    layer.activated.emit(layer.currentIndex())
    assert _shapes(win)[1].layer_id == "L2"
    lock = win.properties_panel.fields["locked"]
    assert isinstance(lock, QCheckBox)
    lock.click()
    assert _shapes(win)[1].locked


def test_multi_selection_shows_count_and_edits_layer_for_all(qtbot: QtBot, tmp_path: Path) -> None:
    win = _window(qtbot, tmp_path)
    _three(win)
    win.layers_panel.add_layer()
    win.tools.select_all()
    assert "x" not in win.properties_panel.fields
    layer = win.properties_panel.fields["layer"]
    assert isinstance(layer, QComboBox)
    layer.setCurrentIndex(layer.findData("L2"))
    layer.activated.emit(layer.currentIndex())
    assert {s.layer_id for s in _shapes(win)} == {"L2"}
    win.undo_stack.undo()
    assert {s.layer_id for s in _shapes(win)} == {"L1"}


# ------------------------------------------------------------------ text / I-05
def _require_fonts() -> None:
    if not available_families():
        pytest.skip("no fonts installed at all")


def _place_text(win: MainWindow, text: str, at: tuple[float, float] = (50, 100)) -> TextShape:
    tool = win.tools.tools["text"]
    tool.prompt = lambda: text  # type: ignore[attr-defined]
    win.tools.set_tool("text")
    _click(win, *at)
    shape = _shapes(win)[-1]
    assert isinstance(shape, TextShape)
    return shape


@pytest.mark.case("I-05")
def test_text_tool_caches_the_outline_and_edits_recompute_it(qtbot: QtBot, tmp_path: Path) -> None:
    _require_fonts()
    win = _window(qtbot, tmp_path)
    before = win.service.document
    shape = _place_text(win, "Kerf")
    assert shape.outline_d
    assert shape.outline_d == outline_for(
        "Kerf", shape.font_family, shape.font_style, shape.size_mm, shape.align
    )
    assert shape.transform[4:] == pytest.approx((50, 100), abs=_tol(win))
    assert win.scene.selected_ids() == {shape.id}

    # editing the text in the Properties dock re-resolves the outline in the same undo step
    edit = win.properties_panel.fields["text"]
    assert isinstance(edit, QLineEdit)
    _enter(edit, "Laser")
    new = _shapes(win)[-1]
    assert isinstance(new, TextShape)
    assert new.text == "Laser"
    assert new.outline_d != shape.outline_d
    assert new.outline_d == outline_for(
        "Laser", new.font_family, new.font_style, new.size_mm, new.align
    )
    # so do size and alignment
    _enter(_field(win, "size_mm"), "20")
    big = _shapes(win)[-1]
    assert isinstance(big, TextShape)
    assert big.size_mm == 20
    assert big.outline_d == retext(new, size_mm=20).outline_d
    assert big.outline_d != new.outline_d

    win.undo_stack.undo()
    assert _shapes(win)[-1] == new
    win.undo_stack.undo()
    assert _shapes(win)[-1] == shape
    win.undo_stack.undo()
    assert win.service.document == before


@pytest.mark.case("I-05")
def test_text_document_saves_loads_and_emits_identical_gcode_without_qt(
    qtbot: QtBot, tmp_path: Path
) -> None:
    _require_fonts()
    win = _window(qtbot, tmp_path)
    _place_text(win, "Kerf")
    edit = win.properties_panel.fields["text"]
    assert isinstance(edit, QLineEdit)
    _enter(edit, "Kerf 7")
    live = win.service.document
    project = tmp_path / "text.kerf"
    win.save_project_to(project)

    machine = win.ctx.machine_profile()

    def gcode(doc: Document, assets: object) -> list[str]:
        _, plan, _ = plan_and_transform(doc, assets, machine, JobOptions(), None)  # type: ignore[arg-type]
        return emit_lines(plan, machine)

    loaded, assets = load_project(project)
    assert loaded.shapes == live.shapes  # outline_d round-trips through the file
    want = gcode(live, win.service.assets)
    assert len(want) > 10
    assert gcode(loaded, assets) == want

    # and the Qt-free CLI, with PySide6 made unimportable, writes the same G-code
    out = tmp_path / "cli.nc"
    script = (
        "import sys; sys.modules['PySide6'] = None; sys.modules['shiboken6'] = None\n"
        "from kerf.cli import main\n"
        f"raise SystemExit(main(['gcode', {str(project)!r}, '-o', {str(out)!r}]))\n"
    )
    env = {"KERF_CONFIG_DIR": str(tmp_path / "cfg"), "KERF_DATA_DIR": str(tmp_path / "data")}
    run = subprocess.run(
        [sys.executable, "-c", script],
        capture_output=True,
        text=True,
        env=_clean_env(env),
        check=False,
    )
    assert run.returncode == 0, run.stderr
    assert out.read_text().splitlines() == want


def _clean_env(extra: dict[str, str]) -> dict[str, str]:
    import os

    keep = {k: v for k, v in os.environ.items() if k in ("PATH", "HOME", "SYSTEMROOT", "LANG")}
    return {**keep, **extra}


def test_blank_text_places_nothing(qtbot: QtBot, tmp_path: Path) -> None:
    _require_fonts()
    win = _window(qtbot, tmp_path)
    win.tools.tools["text"].prompt = lambda: "   "  # type: ignore[attr-defined]
    win.tools.set_tool("text")
    _click(win, 50, 100)
    assert _shapes(win) == []
    win.tools.tools["text"].prompt = lambda: None  # type: ignore[attr-defined]
    _click(win, 50, 100)
    assert _shapes(win) == []


# ------------------------------------------------------------------ layers panel
@pytest.mark.case("UI-01")
def test_layers_panel_add_edit_reorder_remove_with_undo(qtbot: QtBot, tmp_path: Path) -> None:
    win = _window(qtbot, tmp_path, simple_doc())
    lp = win.layers_panel
    start = win.service.document
    assert lp.list.count() == 1

    lp.add_btn.click()
    assert lp.list.count() == 2
    second = lp.current_layer()
    assert second is not None
    assert second.id == "L2"

    lp.name_edit.setText("Engrave")
    lp.name_edit.editingFinished.emit()
    lp.mode_box.setCurrentText("fill")
    lp.mode_box.activated.emit(lp.mode_box.currentIndex())
    lp.output_box.click()  # output off
    lp.set_color("#00ff00")
    lp.speed.setValue(1234)
    lp.speed.editingFinished.emit()
    lp.power_max.setValue(40)
    lp.power_max.editingFinished.emit()
    lp.passes.setValue(2)
    lp.passes.editingFinished.emit()
    lp.air.click()
    lp.interval.setValue(0.2)
    lp.interval.editingFinished.emit()
    la = win.service.document.layers[1]
    assert (la.name, la.mode, la.output, la.color) == ("Engrave", "fill", False, "#00ff00")
    st = la.settings
    assert (st.speed_mm_min, st.power_max_pct, st.passes, st.air_assist) == (1234, 40, 2, True)
    assert st.line_interval_mm == pytest.approx(0.2)

    lp.up_btn.click()  # reorder: Engrave first
    assert [x.id for x in win.service.document.layers] == ["L2", "L1"]
    assert lp.current_layer() is not None
    assert lp.current_layer().id == "L2"  # type: ignore[union-attr]
    lp.down_btn.click()
    assert [x.id for x in win.service.document.layers] == ["L1", "L2"]

    # a layer that still has shapes cannot be removed; an empty one can
    lp.select_layer("L1")
    with pytest.raises(Exception, match="still has shapes"):
        lp.remove_current()
    lp.select_layer("L2")
    lp.remove_btn.setEnabled(True)
    lp.remove_current()
    assert [x.id for x in win.service.document.layers] == ["L1"]

    while win.undo_stack.canUndo():
        win.undo_stack.undo()
    assert win.service.document == start
    assert lp.list.count() == 1


def test_layer_colour_recolours_shapes_on_the_canvas(qtbot: QtBot, tmp_path: Path) -> None:
    win = _window(qtbot, tmp_path, simple_doc())
    win.layers_panel.set_color("#00ff00")
    assert win.scene.items_by_id[uid(1)].pen().color().name() == "#00ff00"


def test_layer_settings_the_model_refuses_revert_the_fields(qtbot: QtBot, tmp_path: Path) -> None:
    win = _window(qtbot, tmp_path, simple_doc())
    lp = win.layers_panel
    lp.power_min.setValue(80)  # above power_max (20): CutSettings refuses
    lp.power_min.editingFinished.emit()
    assert win.service.document.layers[0].settings.power_min_pct == 0
    assert lp.power_min.value() == 0
    assert not win.undo_stack.canUndo()


@pytest.mark.case("UI-01")
def test_preset_save_apply_roundtrip_through_the_shared_store(qtbot: QtBot, tmp_path: Path) -> None:
    win = _window(qtbot, tmp_path, simple_doc())
    lp = win.layers_panel
    lp.speed.setValue(2500)
    lp.speed.editingFinished.emit()
    lp.power_max.setValue(65)
    lp.power_max.editingFinished.emit()
    saved = win.service.document.layers[0].settings
    lp.preset_actions.save("Birch cut")
    stored = win.ctx.config.load_presets().presets
    assert [(p.name, p.mode, p.settings) for p in stored] == [("Birch cut", "line", saved)]

    lp.add_layer()
    assert lp.current_layer().settings != saved  # type: ignore[union-attr]
    assert lp.preset_actions.names() == ["Birch cut"]
    menu = lp.preset_menu
    menu.rebuild()
    sub = menu.findChild(QMenu, "menu_apply_preset")
    assert sub is not None
    assert [a.text() for a in sub.actions()] == ["Birch cut"]
    sub.actions()[0].trigger()
    assert win.service.document.layers[1].settings == saved
    win.undo_stack.undo()
    assert win.service.document.layers[1].settings != saved

    # presets are per mode: a fill layer does not offer a line preset
    lp.mode_box.setCurrentText("fill")
    lp.mode_box.activated.emit(lp.mode_box.currentIndex())
    assert lp.preset_actions.names() == []
    # saving under an existing name replaces it
    lp.preset_actions.save("Birch cut")
    lp.preset_actions.save("Birch cut")
    assert len(win.ctx.config.load_presets().presets) == 2


def test_preset_menu_save_uses_the_injected_name_prompt(qtbot: QtBot, tmp_path: Path) -> None:
    win = _window(qtbot, tmp_path, simple_doc())
    menu = win.layers_panel.preset_menu
    menu._ask_name = lambda: "From menu"
    menu.save_as()
    assert [p.name for p in win.ctx.config.load_presets().presets] == ["From menu"]
    menu._ask_name = lambda: None
    menu.save_as()
    assert len(win.ctx.config.load_presets().presets) == 1


def test_material_dialog_applies_a_recipe_to_the_layer_and_saves_one(
    qtbot: QtBot, tmp_path: Path
) -> None:
    win = _window(qtbot, tmp_path, simple_doc())
    lp = win.layers_panel
    layer = lp.current_layer()
    assert layer is not None
    start = win.service.document
    with win.ctx.materials() as db:
        dlg = MaterialDialog(db, win.ctx.prefs().active_machine, layer)
        qtbot.addWidget(dlg)
        dlg.search("Basswood")
        assert dlg.material_list.count() >= 1
        dlg.material_list.setCurrentRow(0)
        assert dlg.recipe_list.count() >= 1
        assert dlg.selected_recipe() is None
        assert not dlg.apply_btn.isEnabled()  # nothing chosen yet
        dlg.select_recipe(0)
        assert dlg.apply_btn.isEnabled()
        row = dlg.selected_recipe()
        assert row is not None
        lp.apply_recipe(row)
        applied = win.service.document.layers[0]
        assert applied.settings == row.settings
        assert applied.material_recipe_id == row.id

        # tune the layer, then save it back as a recipe of that material
        lp.speed.setValue(4321)
        lp.speed.editingFinished.emit()
        dlg.layer = lp.current_layer()
        rid = dlg.save_layer_as_recipe()
        assert db.get_recipe(rid).settings.speed_mm_min == 4321
        assert db.get_recipe(rid).verified
    win.undo_stack.undo()
    win.undo_stack.undo()
    win.undo_stack.undo()
    assert win.service.document == start


def test_material_dialog_without_a_layer_cannot_apply_or_save(qtbot: QtBot, tmp_path: Path) -> None:
    ctx = make_ctx(tmp_path)
    with ctx.materials() as db:
        dlg = MaterialDialog(db, ctx.prefs().active_machine, None)
        qtbot.addWidget(dlg)
        dlg.material_list.setCurrentRow(0)
        dlg.select_recipe(0)
        assert not dlg.apply_btn.isEnabled()
        assert not dlg.save_btn.isEnabled()
        with pytest.raises(Exception, match="select a material and a layer"):
            dlg.save_layer_as_recipe()


# ------------------------------------------------------------------ wiring
def test_toolbar_menus_and_registry_bindings(qtbot: QtBot, tmp_path: Path) -> None:
    win = _window(qtbot, tmp_path)
    for name in ("select", "rect", "ellipse", "polygon", "star", "path", "text"):
        win.tools.actions[f"tool_{name}"].trigger()
        assert win.canvas.view.tool is win.tools.tools[name]
        assert win.tools.actions[f"tool_{name}"].isChecked()
    mat = win.findChild(type(win.undo_action), "action_materials")
    assert mat is not None
    assert mat.text() == "Materials"
    assert mat.shortcut().toString() == "Ctrl+M"
    assert win.layers_panel.preset_menu.title() == "Presets"
    assert win.docks["layers"].widget() is win.layers_panel
    assert win.docks["properties"].widget() is win.properties_panel


def test_place_image_imports_at_the_given_point_as_one_undo_step(
    qtbot: QtBot, tmp_path: Path
) -> None:
    from tests.support.projects import png_bytes

    win = _window(qtbot, tmp_path)
    img = tmp_path / "pic.png"
    img.write_bytes(png_bytes((40, 20)))
    start = win.service.document
    win.tools.import_file(img, QPointF(100, 120))
    shapes = _shapes(win)
    assert len(shapes) == 1
    assert _box(shapes[0])[:2] == pytest.approx((100, 120))
    assert win.scene.selected_ids() == {shapes[0].id}
    assert len(win.service.document.layers) == 2  # the importer made an image layer
    win.undo_stack.undo()
    assert win.service.document == start
