"""E-06 / X-04: golden G-code is byte-identical to what the project generates (A17, A26)."""

from __future__ import annotations

import sys
from pathlib import Path

import numpy as np
import pytest

from kerf.core.project import load_project
from kerf.gcode.parse import parse_gcode
from kerf.gcode.render import render_preview, save_preview
from scripts import gen_golden as gg

GOLDEN = gg.GOLDEN_DIR
NAMES = [c.name for c in gg.build_cases()]


def test_twelve_golden_projects() -> None:
    assert len(NAMES) == 12
    assert len(set(NAMES)) == 12
    assert {"rotary", "registration"} <= set(NAMES)
    for n in NAMES:
        assert (GOLDEN / f"{n}.kerf").is_file()
        assert (GOLDEN / f"{n}.nc").is_file()


def _check(name: str) -> None:
    case = next(c for c in gg.build_cases() if c.name == name)
    text = gg.gcode_text(case)
    want = (GOLDEN / f"{name}.nc").read_bytes()
    if name == "raster" and sys.platform != "linux":
        # A26: raster goldens are exact only on the reference OS; compare move by move.
        got_m = list(parse_gcode(text.splitlines()))
        want_m = list(parse_gcode(want.decode().splitlines()))
        assert len(got_m) == len(want_m)
        for a, b in zip(got_m, want_m, strict=True):
            assert (a.x, a.y) == pytest.approx((b.x, b.y), abs=1e-3)
            assert a.power == pytest.approx(b.power, abs=1.5e-3)
    else:
        assert text.encode() == want
    # the stored .kerf plans to the same program as the in-code project
    doc, assets = load_project(GOLDEN / f"{name}.kerf")
    assert doc == case.doc
    assert gg.gcode_text(gg.Case(case.name, doc, assets, case.machine, case.ctx)) == text


@pytest.mark.case("E-06")
@pytest.mark.parametrize("name", [n for n in NAMES if n != "rotary"])
def test_golden_byte_identical(name: str) -> None:
    _check(name)


@pytest.mark.case("X-04")
def test_rotary_golden_byte_identical() -> None:
    _check("rotary")


@pytest.mark.case("E-06")
def test_golden_programs_obey_contract() -> None:
    for n in NAMES:
        lines = (GOLDEN / f"{n}.nc").read_text().splitlines()
        code = [ln for ln in lines if not ln.startswith(";")]
        assert code[:3] == ["G21", "G90", "M5 S0"], n
        assert "M5 S0" in code[-2:], n
        assert max(len(ln) for ln in lines) <= 70, n


@pytest.mark.case("E-06")
def test_gen_golden_diff_then_accept(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    out = tmp_path / "g"
    assert gg.main(["--dir", str(out)]) == 1  # nothing there yet: diff, non-zero
    assert not out.exists() or not any(out.iterdir())
    assert "rect" in capsys.readouterr().out
    assert gg.main(["--dir", str(out), "--accept"]) == 0
    assert sorted(p.name for p in out.glob("*.nc")) == sorted(f"{n}.nc" for n in NAMES)
    assert gg.main(["--dir", str(out)]) == 0
    (out / "rect.nc").write_text("G21\n")
    assert gg.main(["--dir", str(out)]) == 1
    assert gg.main([]) == 0  # the committed goldens are current


@pytest.mark.case("E-06")
def test_preview_renders_parsed_moves(tmp_path: Path) -> None:
    case = next(c for c in gg.build_cases() if c.name == "rect")
    moves = list(parse_gcode((GOLDEN / "rect.nc").read_text().splitlines()))
    bed = gg.bed_rect(case.machine)
    img = render_preview(moves, bed, 2.0)
    assert img.size == (int(bed.width * 2), int(bed.height * 2))
    assert img.mode == "RGB"
    arr = np.asarray(img)
    assert tuple(arr[300, 300]) == (255, 255, 255)  # empty bed
    # the rect golden burns along machine y=10 (near the bottom edge): Y is up in the image
    row = img.height - 1 - round(10.0 * 2.0)
    assert (arr[row, 2 * 13 : 2 * 37].sum(axis=1) < 400).any()
    assert (arr[2 * 2, 2 * 13 : 2 * 37] == 255).all()
    out = tmp_path / "p.png"
    save_preview(moves, bed, 2.0, out)
    assert out.read_bytes().startswith(b"\x89PNG")
    with pytest.raises(ValueError, match="px_per_mm"):
        render_preview(moves, bed, 0.0)
