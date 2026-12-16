"""CLI end to end on fakes: L-02..L-07, M-10 (plan §6, A25, A27). No real home directory is used."""

# ruff: noqa: PT018

from __future__ import annotations

import contextlib
import csv
import json
import os
import signal
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

import pytest
from PIL import Image

from kerf.app import batch, commands
from kerf.app.services import JobService
from kerf.grbl.controller import Controller
from kerf.grbl.ports import PortInfo
from kerf.grbl.transport import Transport, TransportClosed
from tests.support.appkit import FakeFarm, make_ctx, run_cli, simple_doc, write_project
from tests.support.timebox import timebox  # noqa: F401  (autouse fixture)

FAKE = "fake://?homing=0&time_scale=0"


def _one_line(err: str) -> bool:
    lines = [ln for ln in err.splitlines() if ln.strip()]
    return len(lines) == 1 and lines[0].startswith("kerf: error: ") and "Traceback" not in err


@pytest.fixture
def need_gcode() -> None:
    pytest.importorskip("kerf.gcode.emit")
    pytest.importorskip("kerf.gcode.preflight")
    pytest.importorskip("kerf.gcode.parse")
    pytest.importorskip("kerf.gcode.render")


# ---------------------------------------------------------------- L-02


@pytest.mark.case("L-02")
def test_gcode_is_deterministic_and_matches_the_api(tmp_path: Path, need_gcode: None) -> None:
    proj = write_project(tmp_path / "p.kerf")
    ctx = make_ctx(tmp_path)
    a, b = tmp_path / "a.nc", tmp_path / "b.nc"
    assert run_cli(ctx, "gcode", "-o", str(a), str(proj))[0] == 0
    assert run_cli(ctx, "gcode", "-o", str(b), str(proj))[0] == 0
    assert a.read_bytes() == b.read_bytes()
    lines = a.read_text().splitlines()
    body = [ln for ln in lines if ln and not ln.startswith(";")]
    assert body[:3] == ["G21", "G90", "M5 S0"]
    assert body[-1].startswith("M5 S0") or body[-2] == "M5 S0"

    from kerf.core.project import load_project
    from kerf.gcode.emit import EmitOptions, emit_gcode
    from kerf.plan.job import plan_job

    doc, store = load_project(proj)
    machine = ctx.config.get_machine("atomstack-a5")
    plan = plan_job(doc, store, machine)
    want = "\n".join(emit_gcode(plan, EmitOptions(s_max=machine.s_max, air=machine.air))) + "\n"
    assert a.read_text() == want


@pytest.mark.case("L-02")
def test_gcode_to_stdout_and_offset_shifts_output(tmp_path: Path, need_gcode: None) -> None:
    proj = write_project(tmp_path / "p.kerf")
    ctx = make_ctx(tmp_path)
    code, out, _ = run_cli(ctx, "gcode", str(proj))
    code2, out2, _ = run_cli(ctx, "gcode", "--offset", "10mm,0", str(proj))
    assert code == code2 == 0
    assert "X50.000" in out and "X60.000" in out2 and out != out2


@pytest.mark.case("L-02")
def test_gcode_register_translates(tmp_path: Path, need_gcode: None) -> None:
    proj = write_project(tmp_path / "p.kerf")
    pts = tmp_path / "pts.json"
    pts.write_text(json.dumps({"design": [[0, 0]], "machine": [[5, 0]]}))
    ctx = make_ctx(tmp_path)
    code, out, _ = run_cli(ctx, "gcode", "--register", str(pts), str(proj))
    assert code == 0 and "X55.000" in out


@pytest.mark.case("L-02")
def test_preview_writes_png_of_bed_size(tmp_path: Path, need_gcode: None) -> None:
    proj = write_project(tmp_path / "p.kerf")
    ctx = make_ctx(tmp_path)
    png = tmp_path / "p.png"
    code, _, err = run_cli(ctx, "preview", "--px-per-mm", "2", "-o", str(png), str(proj))
    assert code == 0, err
    with Image.open(png) as im:
        w, h = im.size
    assert abs(w - 800) <= 1 and abs(h - 820) <= 1  # 400 x 410 mm bed at 2 px/mm


@pytest.mark.case("X-06")
def test_rotary_preview_shows_surface_height(tmp_path: Path, need_gcode: None) -> None:
    # The rotary golden is a 30 mm tall rect at y_scale 1.37; the preview must undo the scale.
    import numpy as np

    golden = Path(__file__).resolve().parents[1] / "golden" / "rotary.kerf"
    png = tmp_path / "r.png"
    code, _, err = run_cli(
        make_ctx(tmp_path), "preview", "--px-per-mm", "4", "-o", str(png), str(golden)
    )
    assert code == 0, err
    with Image.open(png) as im:
        a = np.asarray(im.convert("L"))
    rows = np.flatnonzero((a < 200).any(axis=1))
    assert (rows.max() - rows.min()) / 4 == pytest.approx(30.0, abs=0.5)


# ---------------------------------------------------------------- L-03 (exit 3)


@pytest.mark.case("L-03")
@pytest.mark.parametrize("cmd", ["run", "frame", "batch"])
def test_laser_commands_without_confirm_exit_3_and_send_nothing(tmp_path: Path, cmd: str) -> None:
    farm = FakeFarm()
    ctx = make_ctx(tmp_path, farm)
    target = write_project(tmp_path / "p.kerf")
    if cmd == "batch":
        target = tmp_path / "b.kerfbatch.toml"
        target.write_text('schema_version = 1\n[[job]]\nproject = "p.kerf"\ncopies = 1\n')
    code, out, err = run_cli(ctx, "--port", FAKE, cmd, str(target))
    assert code == 3
    assert "--confirm-safety" in err and _one_line(err)
    assert out == ""
    assert farm.calls == []  # the port was never even opened


# ---------------------------------------------------------------- L-04


@pytest.mark.case("L-04")
def test_run_completes_against_fake(tmp_path: Path, need_gcode: None) -> None:
    farm = FakeFarm()
    ctx = make_ctx(tmp_path, farm)
    proj = write_project(tmp_path / "p.kerf")
    code, _, err = run_cli(ctx, "--port", FAKE, "run", "--confirm-safety", str(proj))
    assert code == 0, err
    sent = farm.sent()
    assert sent[0] == "G21" or "G21" in sent[:3]
    assert any(ln.startswith("G1") for ln in sent)
    assert sent[-1] == "M5 S0"


@pytest.mark.case("L-04")
def test_run_json_is_one_document(tmp_path: Path, need_gcode: None) -> None:
    ctx = make_ctx(tmp_path, FakeFarm())
    proj = write_project(tmp_path / "p.kerf")
    code, out, _ = run_cli(ctx, "--json", "--port", FAKE, "run", "--confirm-safety", str(proj))
    assert code == 0
    doc = json.loads(out)
    assert doc["ok"] is True


@pytest.mark.case("L-04")
def test_run_out_of_bed_is_refused_with_exit_3_and_nothing_streamed(
    tmp_path: Path, need_gcode: None
) -> None:
    farm = FakeFarm()
    ctx = make_ctx(tmp_path, farm)
    proj = write_project(tmp_path / "p.kerf", simple_doc(x=900))
    code, _, err = run_cli(ctx, "--port", FAKE, "run", "--confirm-safety", str(proj))
    assert code == 3 and _one_line(err)
    assert not [x for x in farm.sent() if x != "M5 S0"]  # only the disconnect's laser-off


@pytest.mark.case("L-04")
def test_run_ctrl_c_stops_and_exits_130(
    tmp_path: Path, need_gcode: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    farm = FakeFarm(time_scale=1.0)  # real-time motion so the job is still running
    ctx = make_ctx(tmp_path, farm)
    doc = simple_doc()
    doc.layers[0].settings.speed_mm_min = 600  # about 6 s of cutting at 10 mm/s
    proj = write_project(tmp_path / "p.kerf", doc)

    # Raise from inside the job wait: an asynchronous interrupt_main() can land in a
    # gc callback or __del__, where Python discards it and the job runs to the end.
    def interrupt_once_streaming(*_args: object, **_kwargs: object) -> None:
        end = time.monotonic() + 30
        while time.monotonic() < end:
            if any(x.startswith("G1") for x in farm.fakes[-1].log):
                raise KeyboardInterrupt
            time.sleep(0.01)
        pytest.fail("the job never started streaming")

    monkeypatch.setattr(commands, "wait_job", interrupt_once_streaming)
    code, out, err = run_cli(ctx, "--port", "fake://", "run", "--confirm-safety", str(proj))
    assert code == 130, err
    assert "job stopped and the laser is off" in out + err
    log = farm.fakes[-1].log
    assert "RT:HOLD" in log and "RT:RESET" in log
    assert not any(x.startswith("M3") for x in log)


def _swallowed_sigint() -> None:
    """A real SIGINT whose KeyboardInterrupt is lost, as in a gc callback or __del__."""
    with contextlib.suppress(KeyboardInterrupt):
        signal.raise_signal(signal.SIGINT)


@pytest.mark.case("L-04")
def test_run_discarded_ctrl_c_still_stops_the_job(
    tmp_path: Path, need_gcode: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    farm = FakeFarm(time_scale=1.0)
    ctx = make_ctx(tmp_path, farm)
    doc = simple_doc()
    doc.layers[0].settings.speed_mm_min = 600  # about 6 s of cutting at 10 mm/s
    proj = write_project(tmp_path / "p.kerf", doc)
    real_wait = commands.wait_job

    def lose_interrupt_then_wait(*args: Any, **kwargs: Any) -> None:
        end = time.monotonic() + 30
        while not any(x.startswith("G1") for x in farm.fakes[-1].log):
            assert time.monotonic() < end, "the job never started streaming"
            time.sleep(0.01)
        _swallowed_sigint()
        real_wait(*args, **kwargs)

    monkeypatch.setattr(commands, "wait_job", lose_interrupt_then_wait)
    before = signal.getsignal(signal.SIGINT)
    code, out, err = run_cli(ctx, "--port", "fake://", "run", "--confirm-safety", str(proj))
    assert code == 130, err
    assert "job stopped and the laser is off" in out + err
    log = farm.fakes[-1].log
    assert "RT:HOLD" in log and "RT:RESET" in log
    assert signal.getsignal(signal.SIGINT) is before


@pytest.mark.case("L-04")
def test_run_discarded_ctrl_c_before_streaming_sends_no_job(
    tmp_path: Path, need_gcode: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    farm = FakeFarm()
    ctx = make_ctx(tmp_path, farm)
    proj = write_project(tmp_path / "p.kerf")
    real_load = commands.load_project

    def lose_interrupt_while_loading(path: Path) -> Any:
        _swallowed_sigint()
        return real_load(path)

    monkeypatch.setattr(commands, "load_project", lose_interrupt_while_loading)
    started: list[object] = []
    monkeypatch.setattr(Controller, "run_job", lambda *a, **_k: started.append(a))
    code, _, err = run_cli(ctx, "--port", FAKE, "run", "--confirm-safety", str(proj))
    assert code == 130, err
    assert not started
    assert not [x for x in farm.sent() if x.startswith(("G0", "G1", "M3", "M4"))]


def _write_batch(tmp_path: Path, copies: int, extra: str = "", speed: int = 3000) -> Path:
    doc = simple_doc()
    doc.layers[0].settings.speed_mm_min = speed
    write_project(tmp_path / "p.kerf", doc)
    path = tmp_path / "b.kerfbatch.toml"
    path.write_text(f'schema_version = 1\n[[job]]\nproject = "p.kerf"\ncopies = {copies}\n{extra}')
    return path


@pytest.mark.case("L-04")
def test_batch_discarded_ctrl_c_still_stops_the_job(
    tmp_path: Path, need_gcode: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    farm = FakeFarm(time_scale=1.0)
    ctx = make_ctx(tmp_path, farm)
    path = _write_batch(tmp_path, 1, speed=600)  # about 6 s of cutting at 10 mm/s
    real_wait = batch.wait_job

    def lose_interrupt_then_wait(*args: Any, **kwargs: Any) -> None:
        end = time.monotonic() + 30
        while not any(x.startswith("G1") for x in farm.fakes[-1].log):
            assert time.monotonic() < end, "the job never started streaming"
            time.sleep(0.01)
        _swallowed_sigint()
        real_wait(*args, **kwargs)

    monkeypatch.setattr(batch, "wait_job", lose_interrupt_then_wait)
    before = signal.getsignal(signal.SIGINT)
    code, out, err = run_cli(ctx, "--port", "fake://", "batch", "--confirm-safety", str(path))
    assert code == 130, err
    assert "batch stopped and the laser is off" in out + err
    log = farm.fakes[-1].log
    assert "RT:HOLD" in log and "RT:RESET" in log
    assert signal.getsignal(signal.SIGINT) is before


@pytest.mark.case("L-04")
def test_batch_discarded_ctrl_c_while_loading_sends_no_job(
    tmp_path: Path, need_gcode: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    farm = FakeFarm()
    ctx = make_ctx(tmp_path, farm)
    path = _write_batch(tmp_path, 1, 'prompt = "Load the stock"\n')
    real_load = commands.load_batch

    def lose_interrupt_while_loading(p: Path) -> Any:
        _swallowed_sigint()
        return real_load(p)

    monkeypatch.setattr(commands, "load_batch", lose_interrupt_while_loading)
    asked: list[str] = []
    monkeypatch.setattr(commands, "_tty_prompt", lambda m: asked.append(m) or True)
    started: list[object] = []
    monkeypatch.setattr(Controller, "run_job", lambda *a, **_k: started.append(a))
    code, _, err = run_cli(ctx, "--port", FAKE, "batch", "--confirm-safety", str(path))
    assert code == 130, err
    assert not asked and not started


@pytest.mark.case("L-04")
@pytest.mark.parametrize("when", ["after_copy", "at_prompt"])
def test_batch_discarded_ctrl_c_between_copies_moves_and_burns_nothing_more(
    tmp_path: Path, need_gcode: None, monkeypatch: pytest.MonkeyPatch, when: str
) -> None:
    ctx = make_ctx(tmp_path, FakeFarm())
    path = _write_batch(tmp_path, 2, 'origin_mode = "current_position"\n')
    asked: list[str] = []

    def prompt(message: str) -> bool:
        asked.append(message)
        if when == "at_prompt":
            _swallowed_sigint()
        return True

    waits: list[None] = []
    real_wait = batch.wait_job

    def wait_then_maybe_lose_interrupt(*args: Any, **kwargs: Any) -> None:
        real_wait(*args, **kwargs)
        waits.append(None)
        if when == "after_copy":
            _swallowed_sigint()

    monkeypatch.setattr(commands, "_tty_prompt", prompt)
    monkeypatch.setattr(batch, "wait_job", wait_then_maybe_lose_interrupt)
    moves: list[object] = []
    monkeypatch.setattr(JobService, "go_to", lambda *a, **_k: moves.append(a))
    code, _, err = run_cli(ctx, "--port", FAKE, "batch", "--confirm-safety", str(path))
    assert code == 130, err
    assert len(waits) == 1 and not moves
    assert len(asked) == (1 if when == "at_prompt" else 0)


@pytest.mark.case("L-04")
def test_batch_discarded_ctrl_c_during_the_move_back_burns_nothing_more(
    tmp_path: Path, need_gcode: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    ctx = make_ctx(tmp_path, FakeFarm())
    path = _write_batch(tmp_path, 2, 'origin_mode = "current_position"\n')
    monkeypatch.setattr(commands, "_tty_prompt", lambda _m: True)
    monkeypatch.setattr(JobService, "go_to", lambda *_a, **_k: _swallowed_sigint())
    real_run = Controller.run_job
    started: list[object] = []

    def record(*args: Any, **kwargs: Any) -> Any:
        started.append(args)
        return real_run(*args, **kwargs)

    monkeypatch.setattr(Controller, "run_job", record)
    code, _, err = run_cli(ctx, "--port", FAKE, "batch", "--confirm-safety", str(path))
    assert code == 130, err
    assert len(started) == 1


@pytest.mark.case("L-04")
def test_run_via_module_with_fake_url_and_env_isolation(tmp_path: Path, need_gcode: None) -> None:
    proj = write_project(tmp_path / "p.kerf")
    env = {
        **os.environ,
        "KERF_CONFIG_DIR": str(tmp_path / "cfg"),
        "KERF_DATA_DIR": str(tmp_path / "data"),
        "HOME": str(tmp_path / "home"),
    }
    r = subprocess.run(
        [sys.executable, "-m", "kerf", "--port", FAKE, "run", "--confirm-safety", str(proj)],
        capture_output=True,
        text=True,
        timeout=60,
        env=env,
    )
    assert r.returncode == 0, r.stderr


# ---------------------------------------------------------------- L-05


@pytest.mark.case("L-05")
def test_bad_project_path_is_one_line_exit_1(tmp_path: Path) -> None:
    code, out, err = run_cli(make_ctx(tmp_path), "gcode", str(tmp_path / "missing.kerf"))
    assert code == 1 and out == "" and _one_line(err)


@pytest.mark.case("L-05")
def test_corrupt_project_is_exit_1(tmp_path: Path) -> None:
    bad = tmp_path / "bad.kerf"
    bad.write_bytes(b"not a zip")
    code, _, err = run_cli(make_ctx(tmp_path), "check", str(bad))
    assert code == 1 and _one_line(err)


@pytest.mark.case("L-05")
def test_invalid_unit_in_offset_is_exit_1(tmp_path: Path) -> None:
    proj = write_project(tmp_path / "p.kerf")
    code, _, err = run_cli(make_ctx(tmp_path), "gcode", "--offset", "1furlong,2", str(proj))
    assert code == 1 and _one_line(err) and "furlong" in err


@pytest.mark.case("L-05")
def test_unknown_machine_is_exit_1(tmp_path: Path) -> None:
    proj = write_project(tmp_path / "p.kerf")
    code, _, err = run_cli(make_ctx(tmp_path), "--machine", "nope", "gcode", str(proj))
    assert code == 1 and _one_line(err) and "nope" in err


@pytest.mark.case("L-05")
def test_traceback_only_with_double_verbose(tmp_path: Path) -> None:
    ctx = make_ctx(tmp_path)
    missing = str(tmp_path / "missing.kerf")
    _, _, err1 = run_cli(ctx, "-v", "gcode", missing)
    assert "Traceback" not in err1
    code, _, err2 = run_cli(ctx, "-vv", "gcode", missing)
    assert code == 1 and "Traceback" in err2


@pytest.mark.case("L-05")
def test_usage_errors_exit_2(tmp_path: Path) -> None:
    ctx = make_ctx(tmp_path)
    assert run_cli(ctx, "gcode")[0] == 2  # missing PROJECT
    assert run_cli(ctx, "materials", "frobnicate")[0] == 2
    assert run_cli(ctx, "materials", "show")[0] == 2  # action needs an argument
    assert run_cli(ctx, "--bogus")[0] == 2
    assert run_cli(ctx, "--port", FAKE, "home", "extra")[0] == 2


@pytest.mark.case("L-05")
def test_missing_port_is_usage_error_exit_2(tmp_path: Path) -> None:
    code, _, err = run_cli(make_ctx(tmp_path), "home")
    assert code == 2 and "--port" in err


# ---------------------------------------------------------------- L-07


@pytest.mark.case("L-07")
def test_check_happy_and_blocked(tmp_path: Path, need_gcode: None) -> None:
    ctx = make_ctx(tmp_path)
    ok = write_project(tmp_path / "ok.kerf")
    code, out, err = run_cli(ctx, "check", str(ok))
    assert code == 0, err
    bad = write_project(tmp_path / "bad.kerf", simple_doc(x=900))
    code, out, err = run_cli(ctx, "--json", "check", str(bad))
    assert code == 3
    codes = {i["code"] for i in json.loads(out)["issues"]}
    assert "OUT_OF_BED" in codes


@pytest.mark.case("L-07")
def test_ports_lists_and_json(tmp_path: Path) -> None:
    ports = [PortInfo("/dev/ttyUSB0", "CH340", 0x1A86, 0x7523)]
    ctx = make_ctx(tmp_path, ports=ports)
    code, out, _ = run_cli(ctx, "ports")
    assert code == 0 and "/dev/ttyUSB0" in out
    code, out, _ = run_cli(ctx, "--json", "ports")
    assert json.loads(out)["ports"][0]["device"] == "/dev/ttyUSB0"
    code, out, _ = run_cli(make_ctx(tmp_path), "ports")  # none found is not an error
    assert code == 0


@pytest.mark.case("L-07")
def test_auto_port_without_ports_is_machine_error(tmp_path: Path) -> None:
    code, _, err = run_cli(make_ctx(tmp_path), "--port", "auto", "home")
    assert code == 4 and _one_line(err)


@pytest.mark.case("L-07")
def test_materials_list_show_and_errors(tmp_path: Path) -> None:
    ctx = make_ctx(tmp_path)
    code, out, err = run_cli(ctx, "materials", "list")
    assert code == 0, err
    assert "Basswood" in out
    code, out, _ = run_cli(ctx, "--json", "materials", "--category", "wood", "list")
    rows = json.loads(out)["materials"]
    assert rows and all(r["category"] == "wood" for r in rows)
    mid = rows[0]["id"]
    code, out, _ = run_cli(ctx, "materials", "--laser", "atomstack-a5", "show", str(mid))
    assert code == 0 and "speed" in out.lower()
    code, _, err = run_cli(ctx, "materials", "show", "999999")
    assert code == 1 and _one_line(err)
    code, _, err = run_cli(ctx, "materials", "show", "abc")
    assert code == 1 and _one_line(err)


@pytest.mark.case("M-10")
def test_materials_export_csv_json_and_import(tmp_path: Path) -> None:
    ctx = make_ctx(tmp_path)
    out_csv = tmp_path / "m.csv"
    code, _, err = run_cli(ctx, "materials", "export", str(out_csv))
    assert code == 0, err
    with out_csv.open(encoding="utf-8", newline="") as fh:
        rows = list(csv.reader(fh))
    assert rows[0][:3] == ["material", "category", "thickness_mm"]
    assert len(rows) > 5
    out_json = tmp_path / "m.json"
    assert run_cli(ctx, "materials", "export", str(out_json))[0] == 0
    assert json.loads(out_json.read_text())["materials"]
    ctx2 = make_ctx(tmp_path / "other")
    code, out, _ = run_cli(ctx2, "--json", "materials", "import", str(out_json))
    assert code == 0 and json.loads(out)["added"] == 0  # seeded DB already has them
    code, _, err = run_cli(ctx2, "materials", "import", str(tmp_path / "nope.json"))
    assert code == 1 and _one_line(err)


@pytest.mark.case("L-07")
def test_presets_roundtrip_and_errors(tmp_path: Path) -> None:
    ctx = make_ctx(tmp_path)
    code, out, _ = run_cli(ctx, "presets", "list")
    assert code == 0  # empty library is fine
    lib = {
        "schema_version": 1,
        "presets": [
            {
                "name": "Birch cut",
                "mode": "line",
                "settings": {"speed_mm_min": 300, "power_max_pct": 90},
            }
        ],
    }
    src = tmp_path / "in.json"
    src.write_text(json.dumps(lib))
    assert run_cli(ctx, "presets", "import", str(src))[0] == 0
    code, out, _ = run_cli(ctx, "--json", "presets", "list")
    assert [p["name"] for p in json.loads(out)["presets"]] == ["Birch cut"]
    code, out, _ = run_cli(ctx, "presets", "show", "Birch cut")
    assert code == 0 and "300" in out
    dst = tmp_path / "out.json"
    assert run_cli(ctx, "presets", "export", str(dst))[0] == 0
    assert json.loads(dst.read_text())["presets"][0]["name"] == "Birch cut"
    code, _, err = run_cli(ctx, "presets", "show", "ghost")
    assert code == 1 and _one_line(err)
    src.write_text("{not json")
    code, _, err = run_cli(ctx, "presets", "import", str(src))
    assert code == 1 and _one_line(err)


@pytest.mark.case("L-07")
def test_machines_list_show_export_import_and_errors(tmp_path: Path) -> None:
    ctx = make_ctx(tmp_path)
    code, out, _ = run_cli(ctx, "machines", "list")
    assert code == 0 and "atomstack-a5" in out
    code, out, _ = run_cli(ctx, "--json", "machines", "show", "atomstack-a5")
    assert json.loads(out)["machine"]["bed_w_mm"] == 400
    dst = tmp_path / "a5.json"
    assert run_cli(ctx, "machines", "export", "atomstack-a5", str(dst))[0] == 0
    data = json.loads(dst.read_text())
    data["id"], data["name"] = "my-a5", "My A5"
    dst.write_text(json.dumps(data))
    assert run_cli(ctx, "machines", "import", str(dst))[0] == 0
    code, out, _ = run_cli(ctx, "--json", "machines", "list")
    assert "my-a5" in [m["id"] for m in json.loads(out)["machines"]]
    code, _, err = run_cli(ctx, "machines", "show", "nope")
    assert code == 1 and _one_line(err)
    dst.write_text('{"id": "x"}')
    code, _, err = run_cli(ctx, "machines", "import", str(dst))
    assert code == 1 and _one_line(err)


@pytest.mark.case("L-07")
def test_machine_commands_probe_home_unlock_on_fake(tmp_path: Path) -> None:
    farm = FakeFarm(settings={22: "1"})
    ctx = make_ctx(tmp_path, farm)
    out_file = tmp_path / "probe.json"
    code, _, err = run_cli(ctx, "--port", FAKE, "probe", "-o", str(out_file))
    assert code == 0, err
    probe = json.loads(out_file.read_text())
    assert probe["settings"]["30"] == "1000" and probe["build_info"]
    assert run_cli(ctx, "--port", FAKE, "unlock")[0] == 0
    # bundled A5 profile has no homing -> capability error (exit 1), nothing sent
    code, _, err = run_cli(ctx, "--port", FAKE, "home")
    assert code == 1 and _one_line(err)
    prof = ctx.config.get_machine("atomstack-a5").model_copy(
        update={"id": "homer", "has_homing": True}
    )
    ctx.config.save_machine(prof)
    assert run_cli(ctx, "--machine", "homer", "--port", FAKE, "home")[0] == 0


@pytest.mark.case("L-07")
def test_connect_failure_is_machine_error_exit_4(tmp_path: Path) -> None:
    def refuse(port: str, baud: int) -> Transport:
        raise TransportClosed(f"cannot open {port}")

    code, _, err = run_cli(make_ctx(tmp_path, refuse), "--port", "/dev/ttyNOPE", "unlock")
    assert code == 4 and _one_line(err)


@pytest.mark.case("W-01")
def test_testgrid_command_writes_loadable_project(tmp_path: Path) -> None:
    out = tmp_path / "grid.kerf"
    code, _, err = run_cli(
        make_ctx(tmp_path),
        "testgrid",
        "--powers",
        "20:100:20",
        "--speeds",
        "1000:5000:1000",
        "-o",
        str(out),
    )
    assert code == 0, err
    from kerf.core.project import load_project

    doc, _ = load_project(out)
    assert sum(1 for s in doc.shapes if s.kind == "rect") == 25
    code, _, err = run_cli(make_ctx(tmp_path), "testgrid", "--powers", "50:10:5", "-o", str(out))
    assert code == 1 and _one_line(err)


@pytest.mark.case("L-05")
def test_no_home_directory_writes(tmp_path: Path) -> None:
    ctx = make_ctx(tmp_path)
    run_cli(ctx, "materials", "list")
    assert (tmp_path / "data").is_dir()
    from kerf.app.context import AppContext

    env = {"KERF_CONFIG_DIR": str(tmp_path / "c2"), "KERF_DATA_DIR": str(tmp_path / "d2")}
    c = AppContext.from_env(env)
    assert c.config.root == tmp_path / "c2" and c.data_dir == tmp_path / "d2"
