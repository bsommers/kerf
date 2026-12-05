"""Batch window, test-grid/interval dialogs and autosave recovery in the main window (offscreen).

Machines are FakeGrbl instances from ``FakeFarm``; nothing touches a serial port.
"""

# ruff: noqa: PT018

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

import pytest
from PySide6.QtWidgets import QLabel, QTableWidgetItem
from pytestqt.qtbot import QtBot

from kerf.app.batch import BETWEEN_COPIES
from kerf.app.batch_draft import BatchDraft
from kerf.app.services import JobService, MachineFault
from kerf.core.assets import AssetStore
from kerf.core.project import load_project, save_project
from kerf.grbl.ports import PortInfo
from kerf.gui.batch_window import BatchWindow
from kerf.gui.main_window import MainWindow
from tests.support.appkit import FakeFarm, make_ctx, simple_doc, write_project
from tests.support.timebox import timebox  # noqa: F401  (autouse fixture)
from tests.system.test_gui_machine import PORT, _connect, _idle


def _window(
    qtbot: QtBot, tmp_path: Path, farm: FakeFarm | None = None
) -> tuple[MainWindow, FakeFarm]:
    farm = farm or FakeFarm()
    ctx = make_ctx(tmp_path, farm, [PortInfo(PORT, "CH340", 0x1A86, 0x7523)])
    win = MainWindow(ctx)
    qtbot.addWidget(win)
    win.show()
    return win, farm


class Dialogs:
    """Replaces every modal on the batch window: records them, answers from a script."""

    def __init__(self, win: BatchWindow, answers: list[bool] | None = None) -> None:
        self.prompts: list[str] = []
        self.errors: list[str] = []
        self.answers = answers
        win.prompt_fn = self._prompt
        win.show_error = self.errors.append

    def _prompt(self, message: str) -> bool:
        self.prompts.append(message)
        return self.answers.pop(0) if self.answers else True


def _batch_dir(tmp_path: Path, spec: list[tuple[str, int, str | None]]) -> Path:
    d = tmp_path / "jobs"
    d.mkdir()
    draft = BatchDraft()
    for name, copies, prompt in spec:
        write_project(d / name, simple_doc(name=name))
        draft.add(name, copies=copies, prompt=prompt)
    draft.save(d / "x.kerfbatch.toml")
    return d / "x.kerfbatch.toml"


def _tick(log: list[int]) -> bool:
    log.append(1)
    return True


def _record(log: list[Any], item: object, answer: bool) -> bool:
    log.append(item)
    return answer


def _cell(bw: BatchWindow, row: int, col: int) -> QTableWidgetItem:
    item = bw.table.item(row, col)
    assert item is not None
    return item


def _state(path: Path) -> dict[str, object]:
    out: dict[str, object] = json.loads(path.with_suffix(".state.json").read_text())
    return out


def _ready(qtbot: QtBot, win: MainWindow) -> BatchWindow:
    _connect(qtbot, win)
    qtbot.waitUntil(lambda: _idle(win.machine_panel), timeout=10000)
    return win.open_batch_window()


def _run_and_wait(qtbot: QtBot, bw: BatchWindow) -> None:
    with qtbot.waitSignal(bw._finished, timeout=60000):
        assert bw.run_batch()


@pytest.mark.case("B-01")
def test_gui_batch_two_jobs_two_copies_run_four_times_with_prompts(
    qtbot: QtBot, tmp_path: Path
) -> None:
    path = _batch_dir(tmp_path, [("a.kerf", 2, "Load blank"), ("b.kerf", 2, None)])
    win, farm = _window(qtbot, tmp_path)
    asked: list[int] = []
    win.machine_panel.confirm_safety = lambda: _tick(asked)
    bw = _ready(qtbot, win)
    dlg = Dialogs(bw)
    assert bw.open_batch(str(path))
    assert [(i.project, i.copies, i.prompt) for i in bw.draft.items] == [
        ("a.kerf", 2, "Load blank"),
        ("b.kerf", 2, None),
    ]
    _run_and_wait(qtbot, bw)
    assert dlg.errors == []
    report = bw.report
    assert report is not None and report.executed == 4 and not report.aborted
    assert len(dlg.prompts) == 4  # a.kerf's prompt, then a pause before every later copy
    assert "Load blank" in dlg.prompts[0] and BETWEEN_COPIES not in dlg.prompts[0]
    assert all(BETWEEN_COPIES in m for m in dlg.prompts[1:])
    assert asked == [1]  # the safety questions: once per batch, not once per copy
    assert _state(path)["completed"] == [[0, 0], [0, 1], [1, 0], [1, 1]]
    # four complete runs on the (single) fake machine: every job opens and closes laser-safe
    job = farm.sent()[: len(farm.sent()) // 4]
    assert job[0] == "G21" and job[-1] == "M5 S0" and farm.sent() == job * 4
    assert win.machine_panel.controller is not None
    assert not bw.running and bw.run_button.isEnabled()
    assert win.machine_panel.controller.safety_ack is False  # used up by the last copy


@pytest.mark.case("B-05")
def test_gui_prompt_no_stops_at_the_copy_boundary_and_resume_finishes(
    qtbot: QtBot, tmp_path: Path
) -> None:
    path = _batch_dir(tmp_path, [("a.kerf", 3, "swap")])
    win, _farm = _window(qtbot, tmp_path)
    win.machine_panel.confirm_safety = lambda: True
    bw = _ready(qtbot, win)
    dlg = Dialogs(bw, [True, False])
    bw.open_batch(str(path))
    _run_and_wait(qtbot, bw)
    rep = bw.report
    assert rep is not None and rep.aborted and rep.executed == 1
    assert _state(path)["completed"] == [[0, 0]]
    assert "Resume" in bw.status_label.text()
    qtbot.waitUntil(lambda: _idle(win.machine_panel), timeout=10000)
    bw.resume_box.setChecked(True)
    dlg.answers = None  # resumed copies: prompt answers default to continue
    _run_and_wait(qtbot, bw)
    rep2 = bw.report
    assert rep2 is not None and not rep2.aborted and rep2.executed == 2
    assert _state(path)["completed"] == [[0, 0], [0, 1], [0, 2]]


@pytest.mark.case("B-01")
def test_gui_batch_declined_safety_or_no_machine_sends_nothing(
    qtbot: QtBot, tmp_path: Path
) -> None:
    path = _batch_dir(tmp_path, [("a.kerf", 1, None)])
    win, farm = _window(qtbot, tmp_path)
    bw = win.open_batch_window()
    dlg = Dialogs(bw)
    bw.open_batch(str(path))
    assert not bw.run_batch()  # not connected
    assert dlg.errors and "Connect" in dlg.errors[-1]
    _connect(qtbot, win)
    qtbot.waitUntil(lambda: _idle(win.machine_panel), timeout=10000)
    bw.confirm_safety = lambda: False
    assert not bw.run_batch()
    assert farm.sent() == [] and not path.with_suffix(".state.json").exists()
    assert not bw.running


@pytest.mark.case("B-03")
def test_gui_batch_validates_projects_before_asking_safety(qtbot: QtBot, tmp_path: Path) -> None:
    path = _batch_dir(tmp_path, [("a.kerf", 1, None)])
    (path.parent / "a.kerf").write_bytes(b"not a project")
    win, farm = _window(qtbot, tmp_path)
    asked: list[int] = []
    win.machine_panel.confirm_safety = lambda: _tick(asked)
    bw = _ready(qtbot, win)
    dlg = Dialogs(bw)
    bw.open_batch(str(path))
    assert not bw.run_batch()
    assert asked == [] and dlg.errors and farm.sent() == []


@pytest.mark.case("B-03")
@pytest.mark.parametrize(
    "content",
    [b"\xff\xfe\x00", b"schema_version = 2\n", b"x" * 400_000, b"schema_version = 1\n"],
    ids=["binary", "schema", "oversize", "no_jobs"],
)
def test_gui_opening_a_hostile_batch_shows_an_error_and_keeps_the_list(
    qtbot: QtBot, tmp_path: Path, content: bytes
) -> None:
    good = _batch_dir(tmp_path, [("a.kerf", 1, None)])
    evil = good.parent / "evil.kerfbatch.toml"
    evil.write_bytes(content)
    win, _ = _window(qtbot, tmp_path)
    bw = win.open_batch_window()
    dlg = Dialogs(bw)
    assert bw.open_batch(str(good))
    assert not bw.open_batch(str(evil))
    assert len(dlg.errors) == 1
    assert [i.project for i in bw.draft.items] == ["a.kerf"]  # unchanged
    assert bw.table.rowCount() == 1


@pytest.mark.case("B-01")
def test_gui_batch_editing_saves_and_reloads(qtbot: QtBot, tmp_path: Path) -> None:
    d = tmp_path / "jobs"
    d.mkdir()
    write_project(d / "a.kerf")
    write_project(d / "b.kerf")
    win, _ = _window(qtbot, tmp_path)
    bw = win.open_batch_window()
    dlg = Dialogs(bw)
    bw.add_project(str(d / "a.kerf"))
    bw.add_project(str(d / "b.kerf"))
    _cell(bw, 1, 1).setText("4")  # copies
    _cell(bw, 1, 2).setText("current_position")
    _cell(bw, 0, 3).setText("Swap the sheet")
    bw.table.selectRow(1)
    bw.move_selected(-1)
    assert [i.project for i in bw.draft.items] == [str(d / "b.kerf"), str(d / "a.kerf")]
    target = d / "q.kerfbatch.toml"
    assert bw.save_batch(str(target))
    assert dlg.errors == []
    other = win.open_batch_window()
    Dialogs(other)
    assert other.open_batch(str(target))
    assert [(i.project, i.copies, i.origin_mode, i.prompt) for i in other.draft.items] == [
        ("b.kerf", 4, "current_position", None),
        ("a.kerf", 1, None, "Swap the sheet"),
    ]
    other.table.selectRow(0)
    other.remove_selected()
    assert [i.project for i in other.draft.items] == ["a.kerf"]


@pytest.mark.case("B-03")
def test_gui_bad_cell_edits_are_refused_and_reverted(qtbot: QtBot, tmp_path: Path) -> None:
    d = tmp_path / "jobs"
    d.mkdir()
    write_project(d / "a.kerf")
    win, _ = _window(qtbot, tmp_path)
    bw = win.open_batch_window()
    dlg = Dialogs(bw)
    bw.add_project(str(d / "a.kerf"))
    for col, text in ((1, "0"), (1, "many"), (1, "99999"), (2, "sideways")):
        _cell(bw, 0, col).setText(text)
    assert len(dlg.errors) == 4
    assert bw.draft.items[0].copies == 1 and bw.draft.items[0].origin_mode is None
    assert _cell(bw, 0, 1).text() == "1"
    outside = write_project(tmp_path / "out.kerf")
    bw.add_project(str(outside))
    assert not bw.save_batch(str(d / "x.kerfbatch.toml"))  # outside the batch folder
    assert dlg.errors[-1] and not (d / "x.kerfbatch.toml").exists()


# ------------------------------------------------------------------------ test grid / interval


def _layer_count(win: MainWindow) -> int:
    return len(win.service.document.layers)


@pytest.mark.case("W-01")
def test_testgrid_dialog_adds_one_undo_step(qtbot: QtBot, tmp_path: Path) -> None:
    win, _ = _window(qtbot, tmp_path)
    win._load(simple_doc(), AssetStore(), None)
    before = win.service.document
    dlg = win.open_testgrid()
    dlg.powers_edit.setText("10:30:10")
    dlg.speeds_edit.setText("1000:2000:1000")
    assert dlg.add()
    after = win.service.document
    assert len(after.layers) == len(before.layers) + 6 + 1  # 3 x 2 cells and the labels layer
    assert sum(1 for s in after.shapes if s.kind == "rect") == 6 + 1
    assert win.undo_stack.count() == 1
    win.undo_stack.undo()
    assert win.service.document == before
    win.undo_stack.redo()
    assert win.service.document == after
    assert dlg.add()  # a second grid: layer ids are renamed, not rejected
    assert len({la.id for la in win.service.document.layers}) == len(win.service.document.layers)
    assert win.undo_stack.count() == 2


@pytest.mark.case("W-01")
@pytest.mark.parametrize("bad", ["", "10:5:1", "1:2", "a:b:c", "1:100000:0.001", "10:20:0"])
def test_testgrid_dialog_bad_ranges_change_nothing(qtbot: QtBot, tmp_path: Path, bad: str) -> None:
    win, _ = _window(qtbot, tmp_path)
    before = win.service.document
    dlg = win.open_testgrid()
    dlg.powers_edit.setText(bad)
    assert not dlg.add()
    assert dlg.status_label.text()
    assert win.service.document == before and win.undo_stack.count() == 0


@pytest.mark.case("W-01")
def test_interval_dialog_adds_labelled_cells_in_one_undo_step(qtbot: QtBot, tmp_path: Path) -> None:
    win, _ = _window(qtbot, tmp_path)
    before = win.service.document
    dlg = win.open_interval_test()
    dlg.intervals_edit.setText("0.05:0.15:0.05")
    dlg.speed_spin.setValue(2500)
    dlg.power_spin.setValue(20)
    assert dlg.add()
    fills = [la for la in win.service.document.layers if la.mode == "fill"]
    assert [la.settings.line_interval_mm for la in fills] == [0.05, 0.1, 0.15]
    assert all(la.settings.speed_mm_min == 2500 for la in fills)
    assert win.undo_stack.count() == 1
    win.undo_stack.undo()
    assert win.service.document == before
    dlg.intervals_edit.setText("0.001:0.002:0.001")  # below the 0.01 mm minimum
    assert not dlg.add() and win.undo_stack.count() == 1


@pytest.mark.case("W-01")
def test_engrave_before_cut_reorders_layers_as_one_undo_step(qtbot: QtBot, tmp_path: Path) -> None:
    win, _ = _window(qtbot, tmp_path)
    win.open_interval_test().add()  # the default line layer, then fills, then labels
    win.undo_stack.clear()
    before = [la.id for la in win.service.document.layers]
    assert before[0] == "L1"
    win.apply_engrave_then_cut()
    modes = [la.mode for la in win.service.document.layers]
    assert modes == sorted(modes, key=lambda m: m == "line")  # engraving first, cuts last
    assert [la.id for la in win.service.document.layers][-2:] == ["L1", "labels"]
    assert win.undo_stack.count() == 1
    win.undo_stack.undo()
    assert [la.id for la in win.service.document.layers] == before
    win.undo_stack.redo()
    win.apply_engrave_then_cut()  # already ordered: no new step
    assert win.undo_stack.count() == 1


# ------------------------------------------------------------------------------- autosave (D-07)


def _fast_autosave(win: MainWindow) -> None:
    win.autosave._debounce.setInterval(10)


@pytest.mark.case("D-07")
def test_autosave_on_change_is_debounced_and_cleaned_on_save(qtbot: QtBot, tmp_path: Path) -> None:
    win, _ = _window(qtbot, tmp_path)
    win._load(simple_doc(), AssetStore(), None)
    _fast_autosave(win)
    store_dir = win.ctx.data_dir / "autosave"
    assert not store_dir.exists()
    for _ in range(5):  # five quick edits: a single write
        win.editor.move_shapes([win.service.document.shapes[0].id], 1.0, 0.0)
    qtbot.waitUntil(lambda: win.autosave.writes >= 1, timeout=5000)
    qtbot.wait(100)
    assert win.autosave.writes == 1
    assert (store_dir / "untitled.kerf").is_file()
    assert not list(store_dir.glob(".*.tmp"))
    assert load_project(store_dir / "untitled.kerf")[0] == win.service.document
    target = tmp_path / "saved.kerf"
    win.save_project_to(target)
    assert not list(store_dir.glob("*.kerf")) and not list(store_dir.glob("*.json"))
    win.editor.move_shapes([win.service.document.shapes[0].id], 1.0, 0.0)  # edit the saved file
    qtbot.waitUntil(lambda: win.autosave.writes >= 2, timeout=5000)
    assert len(list(store_dir.glob("*.kerf"))) == 1


@pytest.mark.case("D-07")
def test_periodic_autosave_timer_writes_dirty_work(qtbot: QtBot, tmp_path: Path) -> None:
    win, _ = _window(qtbot, tmp_path)
    win.autosave._debounce.setInterval(60_000)  # only the periodic timer can fire
    win.editor.add_shapes(simple_doc().shapes)
    assert win.autosave.dirty and win.autosave.writes == 0
    win.autosave._periodic.setInterval(20)
    qtbot.waitUntil(lambda: win.autosave.writes == 1, timeout=5000)
    assert not win.autosave.dirty


@pytest.mark.case("D-07")
def test_recovery_is_offered_for_a_newer_autosave_and_restores_it(
    qtbot: QtBot, tmp_path: Path
) -> None:
    project = tmp_path / "work.kerf"
    save_project(simple_doc(name="saved"), AssetStore(), project)
    os.utime(project, (1_000_000, 1_000_000))
    crashed, _ = _window(qtbot, tmp_path)
    crashed.open_project(project)
    _fast_autosave(crashed)
    edited = simple_doc(x=90.0, name="after the edit")
    crashed.editor.replace_document(edited)
    qtbot.waitUntil(lambda: crashed.autosave.writes >= 1, timeout=5000)
    slot = next((crashed.ctx.data_dir / "autosave").glob("*.kerf"))
    os.utime(slot, (2_000_000, 2_000_000))
    crashed.autosave.stop()  # "crash": no close handling is run for this window
    crashed.autosave.dirty = False

    win, _ = _window(qtbot, tmp_path)  # same data dir and config
    seen: list[Any] = []
    win.recovery_prompt = lambda offer: _record(seen, offer, True)
    assert win.offer_recovery()
    assert len(seen) == 1
    assert seen[0].source == project.resolve() and seen[0].name == "after the edit"
    assert win.service.document.name == "after the edit"
    assert win.service.document.shapes[0].transform[4] == 90.0
    assert win.path == project.resolve()
    assert not win.undo_stack.isClean()  # differs from the saved file until it is saved
    assert load_project(project)[0].name == "saved"  # the saved file is untouched
    win.save_project_to(project)
    assert win.autosave.store.pending() == []


@pytest.mark.case("D-07")
def test_declining_recovery_discards_the_autosave(qtbot: QtBot, tmp_path: Path) -> None:
    first, _ = _window(qtbot, tmp_path)
    _fast_autosave(first)
    first.editor.add_shapes(simple_doc().shapes)
    first.autosave.flush()
    slot = first.ctx.data_dir / "autosave" / "untitled.kerf"
    assert slot.is_file()
    first.autosave.stop()
    first.autosave.dirty = False

    win, _ = _window(qtbot, tmp_path)
    prompts: list[object] = []
    win.recovery_prompt = lambda offer: _record(prompts, offer, False)
    assert not win.offer_recovery()
    assert len(prompts) == 1 and not slot.exists()
    assert not win.offer_recovery()  # nothing left to offer


@pytest.mark.case("D-07")
def test_no_offer_when_the_saved_file_is_newer_or_nothing_was_autosaved(
    qtbot: QtBot, tmp_path: Path
) -> None:
    win, _ = _window(qtbot, tmp_path)
    win.recovery_prompt = lambda _o: pytest.fail("must not prompt")
    assert not win.offer_recovery()
    project = tmp_path / "w.kerf"
    save_project(simple_doc(), AssetStore(), project)
    win.open_project(project)
    win.editor.move_shapes([win.service.document.shapes[0].id], 1.0, 0.0)
    win.autosave.flush()
    slot = next((win.ctx.data_dir / "autosave").glob("*.kerf"))
    os.utime(slot, (1_000_000, 1_000_000))  # the project file (now) is newer
    assert win.autosave.store.pending() == []


@pytest.mark.case("D-07")
def test_normal_close_cleans_up_the_autosave(qtbot: QtBot, tmp_path: Path) -> None:
    clean, _ = _window(qtbot, tmp_path / "a")
    project = tmp_path / "c.kerf"
    save_project(simple_doc(), AssetStore(), project)
    clean.open_project(project)
    clean.autosave.touch()
    clean.autosave.flush()
    assert list((clean.ctx.data_dir / "autosave").glob("*.kerf"))
    clean.close()
    assert not list((clean.ctx.data_dir / "autosave").glob("*"))

    dirty, _ = _window(qtbot, tmp_path / "b")
    dirty.editor.add_shapes(simple_doc().shapes)
    dirty.autosave.flush()
    assert (dirty.ctx.data_dir / "autosave" / "untitled.kerf").is_file()


@pytest.mark.case("D-07")
def test_autosave_failure_is_reported_not_raised(
    qtbot: QtBot, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    win, _ = _window(qtbot, tmp_path)

    def boom(*_a: object, **_k: object) -> None:
        raise OSError("disk full")

    monkeypatch.setattr("kerf.core.atomic.os.replace", boom)
    win.editor.add_shapes(simple_doc().shapes)
    assert not win.autosave.flush()
    assert "Autosave failed" in win.statusBar().currentMessage()
    assert win.autosave.dirty  # retried on the next tick


def _dock_label(win: MainWindow) -> QLabel:
    label = win.machine_panel.findChild(QLabel, "machine_batch_status")
    assert label is not None
    return label


@pytest.mark.case("B-08")
def test_dock_batch_line_is_hidden_then_tracks_jobs_copies_and_pauses(
    qtbot: QtBot, tmp_path: Path
) -> None:
    path = _batch_dir(tmp_path, [("a.kerf", 2, None), ("b.kerf", 1, None)])
    win, _farm = _window(qtbot, tmp_path)
    win.machine_panel.confirm_safety = lambda: True
    bw = _ready(qtbot, win)
    label = _dock_label(win)
    assert label.isHidden()
    seen: list[tuple[str, bool]] = []
    bw.open_batch(str(path))
    Dialogs(bw)

    def prompt(_message: str) -> bool:
        seen.append((label.text(), label.isVisible()))
        return True

    bw.prompt_fn = prompt
    texts: list[str] = []
    bw.batch_status.connect(texts.append)
    _run_and_wait(qtbot, bw)
    assert texts == [
        "Batch: job 1 of 2 (a.kerf), copy 1 of 2",
        "Batch: waiting for you before copy 2 of 2",
        "Batch: job 1 of 2 (a.kerf), copy 2 of 2",
        "Batch: waiting for you before copy 1 of 1",
        "Batch: job 2 of 2 (b.kerf), copy 1 of 1",
        "",
    ]
    assert seen == [
        ("Batch: waiting for you before copy 2 of 2", True),
        ("Batch: waiting for you before copy 1 of 1", True),
    ]
    assert label.isHidden() and label.text() == ""
    assert str(tmp_path) not in "".join(texts)


@pytest.mark.case("B-08")
def test_dock_batch_line_hides_after_stop_at_a_pause(qtbot: QtBot, tmp_path: Path) -> None:
    path = _batch_dir(tmp_path, [("a.kerf", 3, None)])
    win, _farm = _window(qtbot, tmp_path)
    win.machine_panel.confirm_safety = lambda: True
    bw = _ready(qtbot, win)
    Dialogs(bw, [False])
    bw.open_batch(str(path))
    _run_and_wait(qtbot, bw)
    rep = bw.report
    assert rep is not None and rep.aborted
    assert _dock_label(win).isHidden()


@pytest.mark.case("B-08")
def test_dock_batch_line_hides_after_a_failed_copy(
    qtbot: QtBot, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = _batch_dir(tmp_path, [("a.kerf", 2, None)])
    win, _farm = _window(qtbot, tmp_path)
    win.machine_panel.confirm_safety = lambda: True
    bw = _ready(qtbot, win)
    dlg = Dialogs(bw)
    bw.open_batch(str(path))
    real = JobService.start
    calls: list[int] = []

    def flaky(self: JobService, *a: Any, **k: Any) -> Any:
        calls.append(1)
        if len(calls) == 2:
            raise MachineFault("boom")
        return real(self, *a, **k)

    monkeypatch.setattr(JobService, "start", flaky)
    _run_and_wait(qtbot, bw)
    assert bw.report is None and dlg.errors and "boom" in dlg.errors[-1]
    assert _dock_label(win).isHidden()


@pytest.mark.case("B-08")
def test_dock_batch_line_hides_when_the_machine_disconnects(qtbot: QtBot, tmp_path: Path) -> None:
    path = _batch_dir(tmp_path, [("a.kerf", 2, None)])
    win, _farm = _window(qtbot, tmp_path)
    win.machine_panel.confirm_safety = lambda: True
    bw = _ready(qtbot, win)
    label = _dock_label(win)
    shown: list[bool] = []
    bw.open_batch(str(path))
    Dialogs(bw)

    def prompt(_m: str) -> bool:
        shown.append(label.isVisible())
        win.machine_panel._on_lost("cable pulled")
        shown.append(label.isVisible())
        return False

    bw.prompt_fn = prompt
    _run_and_wait(qtbot, bw)
    assert shown == [True, False]
    assert label.isHidden()


# ------------------------------------------------------------------- close prompts (UI-11)


class _CloseProbe:
    """Records prompts and machine-panel shutdown; answers the close dialogs from a script."""

    def __init__(self, win: MainWindow, monkeypatch: pytest.MonkeyPatch) -> None:
        from kerf.gui.main_window import CloseChoice

        self.choice = CloseChoice.DISCARD
        self.job_answer = False
        self.unsaved_asked = 0
        self.job_asked = 0
        self.shutdowns = 0
        monkeypatch.setattr(win, "_ask_unsaved", self._unsaved)
        monkeypatch.setattr(win, "_ask_close_during_job", self._job)
        monkeypatch.setattr(win.machine_panel, "shutdown", self._shutdown)

    def _unsaved(self) -> object:
        self.unsaved_asked += 1
        return self.choice

    def _job(self) -> bool:
        self.job_asked += 1
        return self.job_answer

    def _shutdown(self) -> None:
        self.shutdowns += 1


def _dirty_window(
    qtbot: QtBot, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> tuple[MainWindow, _CloseProbe]:
    win, _ = _window(qtbot, tmp_path)
    probe = _CloseProbe(win, monkeypatch)
    win.editor.add_shapes(simple_doc().shapes)
    win.autosave.flush()
    assert (win.ctx.data_dir / "autosave" / "untitled.kerf").is_file()
    return win, probe


@pytest.mark.case("UI-11")
def test_close_clean_does_not_prompt(
    qtbot: QtBot, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    win, _ = _window(qtbot, tmp_path)
    probe = _CloseProbe(win, monkeypatch)
    assert win.close()
    assert probe.unsaved_asked == 0 and probe.job_asked == 0 and probe.shutdowns == 1


@pytest.mark.case("UI-11")
def test_close_save_writes_the_project_and_closes(
    qtbot: QtBot, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from kerf.gui.main_window import CloseChoice

    win, probe = _dirty_window(qtbot, tmp_path, monkeypatch)
    probe.choice = CloseChoice.SAVE
    target = tmp_path / "out.kerf"
    monkeypatch.setattr(
        "kerf.gui.main_window.QFileDialog.getSaveFileName", lambda *_a, **_k: (str(target), "")
    )
    assert win.close()
    assert target.is_file() and load_project(target)[0] == win.service.document
    assert probe.shutdowns == 1
    assert not list((win.ctx.data_dir / "autosave").glob("*.kerf"))


@pytest.mark.case("UI-11")
def test_close_save_cancelled_keeps_the_window_open(
    qtbot: QtBot, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from kerf.gui.main_window import CloseChoice

    win, probe = _dirty_window(qtbot, tmp_path, monkeypatch)
    probe.choice = CloseChoice.SAVE
    monkeypatch.setattr(
        "kerf.gui.main_window.QFileDialog.getSaveFileName", lambda *_a, **_k: ("", "")
    )
    assert not win.close()
    assert win.isVisible() and probe.shutdowns == 0
    assert win.autosave._periodic.isActive()
    assert (win.ctx.data_dir / "autosave" / "untitled.kerf").is_file()


@pytest.mark.case("UI-11")
def test_close_discard_drops_the_autosave(
    qtbot: QtBot, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    win, probe = _dirty_window(qtbot, tmp_path, monkeypatch)
    assert win.close()
    assert probe.unsaved_asked == 1 and probe.shutdowns == 1
    assert not list((win.ctx.data_dir / "autosave").glob("*"))


@pytest.mark.case("UI-11")
def test_close_cancel_changes_nothing(
    qtbot: QtBot, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from kerf.gui.main_window import CloseChoice

    win, probe = _dirty_window(qtbot, tmp_path, monkeypatch)
    probe.choice = CloseChoice.CANCEL
    batch = win.open_batch_window()
    assert not win.close()
    assert win.isVisible() and probe.shutdowns == 0
    assert win.autosave._periodic.isActive()
    assert win.batch_window is batch and batch.isVisible()
    assert (win.ctx.data_dir / "autosave" / "untitled.kerf").is_file()


@pytest.mark.case("UI-11")
def test_close_during_a_job_answered_no_keeps_everything(
    qtbot: QtBot, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    win, _ = _window(qtbot, tmp_path)
    probe = _CloseProbe(win, monkeypatch)
    monkeypatch.setattr(win.machine_panel, "job_active", lambda: True)
    probe.job_answer = False
    assert not win.close()
    assert probe.job_asked == 1 and probe.shutdowns == 0
    assert win.isVisible() and win.autosave._periodic.isActive()


@pytest.mark.case("UI-11")
def test_close_during_a_job_answered_yes_closes(
    qtbot: QtBot, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    win, _ = _window(qtbot, tmp_path)
    probe = _CloseProbe(win, monkeypatch)
    monkeypatch.setattr(win.machine_panel, "job_active", lambda: True)
    probe.job_answer = True
    assert win.close()
    assert probe.job_asked == 1 and probe.shutdowns == 1
