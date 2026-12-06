"""File > Open Recent (UI-10): newest first, no duplicates, at most 10, missing files skipped."""

from __future__ import annotations

from pathlib import Path

import pytest
from pytestqt.qtbot import QtBot

from kerf.gui.main_window import MainWindow
from tests.support.appkit import make_ctx, write_project
from tests.support.timebox import timebox  # noqa: F401  (autouse fixture)


def _window(qtbot: QtBot, tmp_path: Path) -> MainWindow:
    win = MainWindow(make_ctx(tmp_path))
    qtbot.addWidget(win)
    return win


def _entries(win: MainWindow) -> list[str]:
    win.recent_menu.aboutToShow.emit()
    return [a.data() for a in win.recent_menu.actions() if a.data()]


@pytest.mark.case("UI-10")
def test_open_and_save_record_recent_files_most_recent_first(qtbot: QtBot, tmp_path: Path) -> None:
    win = _window(qtbot, tmp_path)
    a = write_project(tmp_path / "a.kerf")
    b = write_project(tmp_path / "b.kerf")
    win.open_project(a)
    win.open_project(b)
    win.open_project(a)  # moves to the top, no duplicate
    assert win.ctx.prefs().recent_files == [str(a.resolve()), str(b.resolve())]
    c = tmp_path / "c.kerf"
    win.save_project_to(c)
    assert win.ctx.prefs().recent_files[0] == str(c.resolve())
    assert _entries(win) == [str(c.resolve()), str(a.resolve()), str(b.resolve())]


@pytest.mark.case("UI-10")
def test_recent_list_is_capped_at_ten(qtbot: QtBot, tmp_path: Path) -> None:
    win = _window(qtbot, tmp_path)
    paths = [write_project(tmp_path / f"p{i}.kerf") for i in range(12)]
    for p in paths:
        win.open_project(p)
    recent = win.ctx.prefs().recent_files
    assert len(recent) == 10
    assert recent[0] == str(paths[-1].resolve())
    assert str(paths[0].resolve()) not in recent


@pytest.mark.case("UI-10")
def test_menu_skips_missing_files_and_opens_the_chosen_one(qtbot: QtBot, tmp_path: Path) -> None:
    win = _window(qtbot, tmp_path)
    a = write_project(tmp_path / "a.kerf")
    gone = write_project(tmp_path / "gone.kerf")
    win.open_project(a)
    win.open_project(gone)
    gone.unlink()
    win.new_project()
    assert _entries(win) == [str(a.resolve())]
    action = next(x for x in win.recent_menu.actions() if x.data() == str(a.resolve()))
    action.trigger()
    assert win.path is not None
    assert win.path.resolve() == a.resolve()


@pytest.mark.case("UI-10")
def test_clear_empties_the_list_and_disables_the_menu(qtbot: QtBot, tmp_path: Path) -> None:
    win = _window(qtbot, tmp_path)
    win.open_project(write_project(tmp_path / "a.kerf"))
    _entries(win)
    win.recent_clear_action.trigger()
    assert win.ctx.prefs().recent_files == []
    assert _entries(win) == []
    assert not win.recent_clear_action.isEnabled()


@pytest.mark.case("UI-10")
def test_a_failed_open_is_not_recorded(qtbot: QtBot, tmp_path: Path) -> None:
    win = _window(qtbot, tmp_path)
    bad = tmp_path / "bad.kerf"
    bad.write_bytes(b"not a project")
    with pytest.raises(Exception):  # noqa: B017, PT011
        win.open_project(bad)
    assert win.ctx.prefs().recent_files == []
