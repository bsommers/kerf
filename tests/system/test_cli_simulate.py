"""`kerf simulate`: dry-run a project through the real job path on the built-in simulator."""

# ruff: noqa: PT018

from __future__ import annotations

import json
import math
from pathlib import Path
from typing import Any

import pytest
from PIL import Image

import kerf.app.commands as commands
from kerf.app.simulator import SimStats, check_speed, trace_stats
from kerf.grbl.fake import FakeGrbl, TraceSeg
from tests.support.appkit import make_ctx, run_cli, simple_doc, write_project

_PERIMETER = 60.0  # the 20 x 10 mm rectangle outline


@pytest.fixture
def fakes(monkeypatch: pytest.MonkeyPatch) -> list[FakeGrbl]:
    made: list[FakeGrbl] = []
    real = commands.open_transport

    def spy(url: str, baud: int) -> Any:
        t = real(url, baud)
        assert isinstance(t, FakeGrbl)
        made.append(t)
        return t

    monkeypatch.setattr(commands, "open_transport", spy)
    return made


def _json(out: str) -> dict[str, Any]:
    data = json.loads(out)
    assert isinstance(data, dict)
    return data


@pytest.mark.case("SIM-07")
def test_instant_run_reports_lengths_and_lines(tmp_path: Path) -> None:
    ctx = make_ctx(tmp_path)
    proj = write_project(tmp_path / "p.kerf")
    code, out, err = run_cli(ctx, "simulate", "--instant", str(proj))
    assert code == 0, err
    assert "simulated" in out and "burn" in out
    code, out, err = run_cli(ctx, "--json", "simulate", "--instant", str(proj))
    assert code == 0, err
    d = _json(out)
    assert d["burn_mm"] == pytest.approx(_PERIMETER, abs=0.01)
    assert d["travel_mm"] > 0
    code, gout, err = run_cli(ctx, "--json", "gcode", str(proj))
    assert code == 0, err
    assert d["lines"] == _json(gout)["lines"]
    assert d["max_power_pct"] == pytest.approx(20.0)
    assert d["instant"] is True and d["speed"] is None
    # exact job time at 1x even when instant: 60 mm burn at 100 mm/s plus the rapids
    assert d["machine_seconds"] >= 0.6


@pytest.mark.case("SIM-08")
def test_json_shape(tmp_path: Path) -> None:
    ctx = make_ctx(tmp_path)
    proj = write_project(tmp_path / "p.kerf")
    code, out, err = run_cli(ctx, "--json", "simulate", "--speed", "1000", str(proj))
    assert code == 0, err
    d = _json(out)
    assert set(d) == {
        "ok", "lines", "speed", "instant", "machine_seconds", "est_seconds", "wall_seconds",
        "burn_mm", "travel_mm", "max_power_pct", "segments", "png",
    }  # fmt: skip
    assert d["ok"] is True and d["speed"] == 1000 and d["png"] is None


@pytest.mark.case("SIM-09")
@pytest.mark.parametrize(
    "args",
    [
        ["--speed", "0"],
        ["--speed", "-5"],
        ["--speed", "1001"],
        ["--speed", "nan"],
        ["--speed", "10", "--instant"],
    ],
)
def test_speed_validation_exits_2(tmp_path: Path, args: list[str]) -> None:
    ctx = make_ctx(tmp_path)
    proj = write_project(tmp_path / "p.kerf")
    code, out, err = run_cli(ctx, "simulate", *args, str(proj))
    assert code == 2 and out == ""
    assert err


@pytest.mark.case("SIM-09")
def test_port_other_than_fake_is_refused(tmp_path: Path, fakes: list[FakeGrbl]) -> None:
    ctx = make_ctx(tmp_path)
    proj = write_project(tmp_path / "p.kerf")
    code, _, err = run_cli(ctx, "--port", "/dev/ttyUSB0", "simulate", "--instant", str(proj))
    assert code == 2 and "simulator" in err and not fakes
    code, _, err = run_cli(ctx, "--port", "fake://", "simulate", "--instant", str(proj))
    assert code == 0, err


@pytest.mark.case("SIM-10")
def test_blocking_preflight_exits_3_and_sends_nothing(
    tmp_path: Path, fakes: list[FakeGrbl]
) -> None:
    ctx = make_ctx(tmp_path)
    bad = write_project(tmp_path / "bad.kerf", simple_doc(x=900))
    code, out, err = run_cli(ctx, "simulate", "--instant", str(bad))
    assert code == 3 and out == ""
    assert "OUT_OF_BED" in err
    assert fakes[-1].motion_seconds == 0.0
    assert fakes[-1].trace_since(0)[1] == []


@pytest.mark.case("SIM-11")
def test_png_shows_burns_and_rapids(tmp_path: Path) -> None:
    ctx = make_ctx(tmp_path)
    proj = write_project(tmp_path / "p.kerf")
    png = tmp_path / "out.png"
    code, out, err = run_cli(
        ctx, "--json", "simulate", "--instant", "--png", str(png), "--px-per-mm", "2", str(proj)
    )
    assert code == 0, err
    assert _json(out)["png"] == str(png)
    img = Image.open(png).convert("RGB")
    assert img.size[0] > 100
    colours = {c: n for n, c in img.getcolors(maxcolors=1 << 20) or []}
    burns = sum(n for c, n in colours.items() if c[1] == 0 and c[2] == 0 and c[0] > 0)
    assert burns > 100
    assert (190, 215, 255) in colours
    assert not list(tmp_path.glob(".*.tmp"))


@pytest.mark.case("SIM-11")
def test_bad_png_parent_exits_2_before_running(tmp_path: Path, fakes: list[FakeGrbl]) -> None:
    ctx = make_ctx(tmp_path)
    proj = write_project(tmp_path / "p.kerf")
    code, _, err = run_cli(
        ctx, "simulate", "--instant", "--png", str(tmp_path / "no" / "x.png"), str(proj)
    )
    assert code == 2 and "folder" in err and not fakes
    code, _, err = run_cli(
        ctx, "simulate", "--instant", "--png", str(tmp_path / "x.png"), "--px-per-mm", "11",
        str(proj),
    )  # fmt: skip
    assert code == 2 and "--px-per-mm" in err


@pytest.mark.case("SIM-12")
def test_fast_realtime_run_matches_the_planned_estimate(tmp_path: Path) -> None:
    ctx = make_ctx(tmp_path)
    proj = write_project(tmp_path / "p.kerf")
    code, out, err = run_cli(ctx, "--json", "simulate", "--speed", "1000", str(proj))
    assert code == 0, err
    d = _json(out)
    assert d["machine_seconds"] == pytest.approx(
        d["est_seconds"], rel=0.3, abs=0.5
    )  # the fake rapids at 3000 mm/min
    assert d["wall_seconds"] < 5


@pytest.mark.case("SIM-13")
def test_stats_and_speed_helpers() -> None:
    segs = [
        TraceSeg(0, 0, 3, 4, 0.0),
        TraceSeg(3, 4, 3, 14, 0.5),
        TraceSeg(3, 14, 3, 4, 1.0),
    ]
    st = trace_stats(segs)
    assert st == SimStats(3, 20.0, 5.0, 1.0)
    assert math.isclose(st.burn_mm, 20.0)
    assert check_speed(None, False) == 100.0
    assert check_speed(None, True) == 0.0
    for bad in (0.0, -1.0, 1000.5, float("inf")):
        with pytest.raises(ValueError, match="--speed"):
            check_speed(bad, False)
    with pytest.raises(ValueError, match="exclusive"):
        check_speed(5.0, True)


@pytest.mark.case("SIM-14")
def test_ctrl_c_stops_the_job_and_exits_130(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, fakes: list[FakeGrbl]
) -> None:
    def interrupt(*_a: Any, **_k: Any) -> None:
        raise KeyboardInterrupt

    monkeypatch.setattr(commands, "wait_job", interrupt)
    ctx = make_ctx(tmp_path)
    proj = write_project(tmp_path / "p.kerf")
    code, out, _ = run_cli(ctx, "simulate", "--speed", "1", str(proj))
    assert code == 130
    assert "interrupted" in out
