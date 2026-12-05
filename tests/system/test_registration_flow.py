"""Registration end to end: the CLI ``--register`` file and the dialog on FakeGrbl (offscreen)."""

# ruff: noqa: PT018

from __future__ import annotations

import json
import re
from datetime import UTC, datetime
from pathlib import Path

import pytest
from pytestqt.qtbot import QtBot

from kerf.app.services import JobOptions
from kerf.core.assets import AssetStore
from kerf.core.camera import BedAlignment
from kerf.core.geometry import Pt
from kerf.grbl.controller import ControllerState
from kerf.grbl.ports import PortInfo
from kerf.grbl.protocol import MachineState
from kerf.gui.machine_panel import MachinePanel
from kerf.gui.main_window import MainWindow
from kerf.gui.registration_dialog import RegistrationDialog
from tests.support.appkit import FakeFarm, make_ctx, run_cli, simple_doc, write_project
from tests.support.timebox import timebox  # noqa: F401  (autouse fixture)

PORT = "/dev/ttyUSB0"
READY = ControllerState.READY


# ------------------------------------------------------------------------------- CLI


def _cli_points(tmp_path: Path, text: str | bytes, name: str = "pts.json") -> Path:
    path = tmp_path / name
    if isinstance(text, bytes):
        path.write_bytes(text)
    else:
        path.write_text(text)
    return path


@pytest.mark.case("K-02")
@pytest.mark.parametrize(
    "text",
    [
        "{not json",
        "[]",
        '{"design": [[0,0]]}',
        '{"design": [[0,0,1]], "machine": [[1,1]]}',
        '{"design": [["a","b"]], "machine": [[1,1]]}',
        '{"design": [[NaN,0]], "machine": [[1,1]]}',
        '{"design": [[0,0],[0.1,0]], "machine": [[1,1],[5,5]]}',
        '{"design": [[0,0]], "machine": [[1,1]], "mode": "bogus"}',
        '{"design": [[0,0]], "machine": [[1,1],[2,2]]}',
        '{"design": [[0,0],[10,0]], "machine": [[0,0],[20,0]], "mode": "similarity"}',
        b"\xff\xfe\x00",
        "[" * 200000,
        " " * 400000 + "{}",
    ],
)
def test_cli_register_rejects_bad_files_with_one_line_error(
    tmp_path: Path, text: str | bytes
) -> None:
    proj = write_project(tmp_path / "p.kerf")
    pts = _cli_points(tmp_path, text)
    code, out, err = run_cli(make_ctx(tmp_path), "gcode", "--register", str(pts), str(proj))
    assert code != 0 and out == ""
    lines = [ln for ln in err.splitlines() if ln.strip()]
    assert len(lines) == 1 and lines[0].startswith("kerf: error: ") and "Traceback" not in err


@pytest.mark.case("K-02")
def test_cli_register_missing_file_and_registration_command(tmp_path: Path) -> None:
    proj = write_project(tmp_path / "p.kerf")
    ctx = make_ctx(tmp_path)
    code, _, err = run_cli(ctx, "gcode", "--register", str(tmp_path / "nope.json"), str(proj))
    assert code != 0 and "kerf: error:" in err and "Traceback" not in err
    good = _cli_points(
        tmp_path, json.dumps({"design": [[0, 0], [10, 0]], "machine": [[1, 2], [11, 2]]})
    )
    code, out, err = run_cli(ctx, "gcode", "--register", str(good), str(proj))
    assert code == 0, err
    assert "X51.000 Y52.000" in out  # the rect corner (50, 50) moved by (1, 2)


# ------------------------------------------------------------------------------- dialog


def _window(qtbot: QtBot, tmp_path: Path, farm: FakeFarm | None = None) -> MainWindow:
    farm = farm or FakeFarm()
    ctx = make_ctx(tmp_path, farm, [PortInfo(PORT, "CH340", 0x1A86, 0x7523)])
    win = MainWindow(ctx)
    qtbot.addWidget(win)
    win.show()
    win._load(simple_doc(), AssetStore(), None)
    win.machine_panel.confirm_safety = lambda: True
    panel = win.machine_panel
    panel.connect_button.click()
    qtbot.waitUntil(
        lambda: panel.controller is not None and panel.controller.state is READY, timeout=10000
    )
    return win


def _firing(panel: MachinePanel) -> bool:
    return bool(panel._firing)


def _reg(win: MainWindow) -> object:
    return win.service.document.job.registration


def _ack(win: MainWindow) -> bool:
    c = win.machine_panel.controller
    return c is not None and c.safety_ack


def _ready(win: MainWindow) -> bool:
    c = win.machine_panel.controller
    return c is not None and c.state is READY


def _idle(win: MainWindow) -> bool:
    c = win.machine_panel.controller
    st = c.last_status if c else None
    return st is not None and st.state is MachineState.IDLE


def _open(qtbot: QtBot, win: MainWindow) -> RegistrationDialog:
    win.open_registration()
    dlg = win.registration_dialog
    qtbot.addWidget(dlg)
    return dlg


def _capture_at(
    qtbot: QtBot, win: MainWindow, dlg: RegistrationDialog, design: Pt, machine: Pt
) -> None:
    """Pick a design point (snapped), jog the head to the feature, capture the position."""
    dlg.set_design_point(Pt(design.x + 0.4, design.y - 0.3))
    assert dlg.snap_design()
    assert (dlg.design_point().x, dlg.design_point().y) == (design.x, design.y)
    win.machine_panel.go_to(machine.x, machine.y)
    qtbot.waitUntil(
        lambda: _idle(win) and win.machine_panel.jobs is not None and _at(win, machine),
        timeout=10000,
    )
    assert dlg.capture_position()


def _at(win: MainWindow, p: Pt) -> bool:
    jobs = win.machine_panel.jobs
    assert jobs is not None
    w = jobs.wpos(0.5)
    return w is not None and abs(w.x - p.x) < 0.01 and abs(w.y - p.y) < 0.01


@pytest.mark.case("K-01")
def test_dialog_flow_capture_solve_apply_and_gcode_is_transformed(
    qtbot: QtBot, tmp_path: Path
) -> None:
    farm = FakeFarm()
    win = _window(qtbot, tmp_path, farm)
    dlg = _open(qtbot, win)

    # the rect's corners are (50,50) (70,50) (70,60) (50,60); the material sits 3 mm right, 2 up
    _capture_at(qtbot, win, dlg, Pt(50.0, 50.0), Pt(53.0, 52.0))
    _capture_at(qtbot, win, dlg, Pt(70.0, 50.0), Pt(73.0, 52.0))
    assert dlg.points.count() == 2
    assert dlg.solve()
    assert "rigid fit" in dlg.report.text() and "0.000 mm" in dlg.report.text()
    assert _reg(win) is None  # nothing applied yet
    assert dlg.apply()

    reg = win.service.document.job.registration
    assert reg is not None
    assert reg == pytest.approx((1.0, 0.0, 0.0, 1.0, 3.0, 2.0), abs=1e-6)
    assert win.service.document.job.registration_wco is not None
    win.undo_stack.undo()  # applying is one undo step
    assert _reg(win) is None
    win.undo_stack.redo()
    assert _reg(win) is not None

    # burn through the only start path; the emitted G-code carries the registration shift
    jobs = win.machine_panel.jobs
    assert jobs is not None
    qtbot.waitUntil(lambda: _idle(win), timeout=10000)
    farm.fakes[-1].log.clear()
    running = jobs.start(
        win.service.document, win.service.assets, JobOptions(), confirm_safety=True
    )
    win.machine_panel.track_job(running)
    qtbot.waitUntil(lambda: any(x.startswith("G1") for x in farm.sent()), timeout=15000)
    qtbot.waitUntil(lambda: _ready(win), timeout=15000)
    sent = " ".join(farm.sent())
    xs = {float(m) for m in re.findall(r"X(-?\d+\.\d+)", sent)}
    ys = {float(m) for m in re.findall(r"Y(-?\d+\.\d+)", sent)}
    assert 53.0 in xs and 73.0 in xs and 52.0 in ys and 62.0 in ys
    assert 50.0 not in xs and 70.0 not in xs  # the untransformed corners are never cut


@pytest.mark.case("K-02")
def test_dialog_rejects_bad_solves_and_stale_offsets(qtbot: QtBot, tmp_path: Path) -> None:
    win = _window(qtbot, tmp_path)
    dlg = _open(qtbot, win)
    assert not dlg.solve()  # no points
    assert "Cannot solve" in dlg.report.text()
    assert not dlg.apply_button.isEnabled()
    dlg.set_design_point(Pt(50.0, 50.0))
    assert dlg.capture_position()
    dlg.set_design_point(Pt(50.1, 50.0))  # 0.1 mm from the first: coincident
    win.machine_panel.go_to(20.0, 20.0)
    qtbot.waitUntil(lambda: _at(win, Pt(20.0, 20.0)), timeout=10000)
    assert dlg.capture_position()
    assert not dlg.solve()
    assert "closer than" in dlg.report.text()
    dlg.remove_last()
    assert dlg.points.count() == 1
    assert not dlg.apply()  # solved fit was dropped


@pytest.mark.case("K-01")
def test_dialog_jog_pad_and_camera_click_capture(qtbot: QtBot, tmp_path: Path) -> None:
    win = _window(qtbot, tmp_path)
    dlg = _open(qtbot, win)
    dlg.jog_pad.buttons["right"].click()  # default step 1 mm, through the machine panel
    qtbot.waitUntil(lambda: _at(win, Pt(1.0, 0.0)), timeout=10000)
    dlg.set_design_point(Pt(50.0, 50.0))
    assert dlg.capture_position()
    assert (dlg.draft.machine[0].x, dlg.draft.machine[0].y) == pytest.approx((1.0, 0.0), abs=0.01)

    # without an alignment the camera click is refused; with one it maps pixels to bed mm
    assert not dlg.capture_pixel(Pt(100.0, 100.0))
    assert "not aligned" in dlg.report.text()
    cam = win.camera_dock.service
    al = BedAlignment(
        setup_profile=cam.setup_name,
        H=[[0.5, 0.0, 10.0], [0.0, 0.5, 20.0], [0.0, 0.0, 1.0]],
        residual_mm=0.3,
        created_at=datetime.now(UTC),
    )
    cam._save(cam.calibration().model_copy(update={"alignments": {cam.setup_name: al}}))
    dlg.set_design_point(Pt(70.0, 50.0))
    assert dlg.capture_pixel(Pt(100.0, 100.0))
    assert (dlg.draft.machine[1].x, dlg.draft.machine[1].y) == pytest.approx((60.0, 70.0))
    assert dlg.points.count() == 2


@pytest.mark.case("K-01")
def test_dialog_pick_tool_snaps_and_restores_the_previous_tool(
    qtbot: QtBot, tmp_path: Path
) -> None:
    win = _window(qtbot, tmp_path)
    dlg = _open(qtbot, win)
    view = win.canvas.view
    before = view.tool
    dlg.start_pick()
    assert view.tool is not before
    tool = view.tool
    assert tool is not None

    class _Press:
        def button(self) -> object:
            from PySide6.QtCore import Qt

            return Qt.MouseButton.LeftButton

    from PySide6.QtCore import QPointF

    assert tool.press(QPointF(69.2, 60.5), _Press())  # type: ignore[arg-type]
    assert view.tool is before
    assert (dlg.design_point().x, dlg.design_point().y) == (70.0, 60.0)


@pytest.mark.case("K-01")
def test_fire_pointer_goes_through_hold_to_fire_and_the_ack(qtbot: QtBot, tmp_path: Path) -> None:
    win = _window(qtbot, tmp_path)
    panel = win.machine_panel
    dlg = _open(qtbot, win)
    c = panel.controller
    assert c is not None and not _ack(win)
    panel.confirm_safety = lambda: False  # operator declines
    dlg.fire_button.pressed.emit()
    assert not _ack(win) and not _firing(panel)
    panel.confirm_safety = lambda: True
    dlg.fire_button.pressed.emit()
    assert _ack(win) and _firing(panel)
    dlg.fire_button.released.emit()
    assert not _firing(panel)
    dlg.fire_button.pressed.emit()
    dlg.close()  # closing the dialog switches the pointer off
    assert not _firing(panel)


@pytest.mark.case("K-01")
def test_clear_registration_restores_normal_origin(qtbot: QtBot, tmp_path: Path) -> None:
    win = _window(qtbot, tmp_path)
    dlg = _open(qtbot, win)
    for design, machine in ((Pt(50, 50), Pt(51, 51)), (Pt(70, 50), Pt(71, 51))):
        dlg.set_design_point(design)
        dlg._add(machine, Pt(0.0, 0.0))
    assert dlg.solve() and dlg.apply()
    assert _reg(win) is not None
    dlg.clear_job()
    assert _reg(win) is None
    assert win.service.document.job.registration_wco is None
