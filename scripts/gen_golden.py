"""Build the golden projects from code; write .kerf and .nc only with --accept.

Usage: uv run python scripts/gen_golden.py [--accept] [--dir DIR]
Without --accept it prints a diff against the stored files and exits 1 if anything differs.
Review the diff by hand before accepting; the goldens are the contract (plan 6, E-06, X-04).
"""

from __future__ import annotations

import argparse
import difflib
import io
import sys
from collections.abc import Callable, Iterator, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from uuid import UUID

import numpy as np
from PIL import Image

from kerf.core.assets import AssetStore
from kerf.core.document import (
    Document,
    EllipseShape,
    ImageShape,
    JobSettings,
    Layer,
    PathShape,
    PolygonShape,
    RectShape,
    RotarySettings,
    Shape,
    TextShape,
)
from kerf.core.geometry import Pt, Rect, compose, rotate_deg, translate
from kerf.core.machine import MachineProfile
from kerf.core.project import load_project, save_project
from kerf.gcode.emit import EmitOptions, emit_gcode
from kerf.plan.job import JobContext, apply_job_transforms, plan_job

ROOT = Path(__file__).resolve().parents[1]
GOLDEN_DIR = ROOT / "tests" / "golden"
_T0 = datetime(2026, 1, 1, tzinfo=UTC)


@dataclass(frozen=True)
class Case:
    name: str
    doc: Document
    assets: AssetStore
    machine: MachineProfile
    ctx: JobContext


def _uid(n: int) -> UUID:
    return UUID(int=n)


def _machine(**kw: object) -> MachineProfile:
    base: dict[str, object] = {
        "id": "golden",
        "name": "Golden",
        "vendor": "Kerf",
        "model": "test",
        "bed_w_mm": 400.0,
        "bed_h_mm": 410.0,
        "s_max": 1000,
    }
    return MachineProfile.model_validate({**base, **kw})


def _layer(lid: str, mode: str, **settings: object) -> Layer:
    st = {"speed_mm_min": 1200.0, "power_max_pct": 60.0, **settings}
    return Layer.model_validate(
        {"id": lid, "name": lid, "color": "#000000", "mode": mode, "settings": st}
    )


def _doc(
    name: str,
    shapes: Sequence[Shape],
    layers: Sequence[Layer],
    job: JobSettings | None = None,
    rotary: RotarySettings | None = None,
) -> Document:
    return Document(
        id=_uid(0x1000),
        name=name,
        shapes=list(shapes),
        layers=list(layers),
        job=job or JobSettings(),
        rotary=rotary,
        created_at=_T0,
        modified_at=_T0,
    )


def _png(img: np.ndarray) -> bytes:
    """Stored (uncompressed) deflate so the bytes do not depend on the zlib build."""
    buf = io.BytesIO()
    Image.fromarray(img, "L").save(buf, "PNG", compress_level=0, optimize=False)
    return buf.getvalue()


def _case(
    name: str,
    shapes: Sequence[Shape],
    layers: Sequence[Layer],
    *,
    job: JobSettings | None = None,
    rotary: RotarySettings | None = None,
    machine: MachineProfile | None = None,
    ctx: Callable[[MachineProfile], JobContext] | None = None,
    assets: AssetStore | None = None,
) -> Case:
    m = machine or _machine()
    d = _doc(name, shapes, layers, job, rotary)
    c = ctx(m) if ctx else JobContext(d.job.origin_mode, None, None, m)
    return Case(name, d, assets or AssetStore(), m, c)


def _rect(n: int, lid: str, x: float, y: float, w: float, h: float, r: float = 0.0) -> RectShape:
    return RectShape(id=_uid(n), layer_id=lid, w=w, h=h, corner_radius=r, transform=translate(x, y))


def build_cases() -> list[Case]:
    cases: list[Case] = []
    line = _layer("L", "line")
    cases.append(_case("rect", [_rect(1, "L", 10, 10, 30, 20, 3)], [line]))
    cases.append(
        _case(
            "ellipse",
            [EllipseShape(id=_uid(2), layer_id="L", rx=15, ry=8, transform=translate(40, 30))],
            [line],
        )
    )
    cases.append(
        _case(
            "polygon",
            [
                PolygonShape(
                    id=_uid(3),
                    layer_id="L",
                    sides=5,
                    radius=20,
                    star_inner_ratio=0.45,
                    transform=translate(30, 30),
                )
            ],
            [line],
        )
    )
    cases.append(
        _case(
            "path",
            [PathShape(id=_uid(4), layer_id="L", d="M10 10 C20 40 40 40 50 10 L30 0 Z")],
            [line],
        )
    )
    cases.append(
        _case(
            "text",
            [
                TextShape(
                    id=_uid(5),
                    layer_id="L",
                    text="K",
                    font_family="Sans",
                    font_style="Regular",
                    size_mm=10,
                    align="left",
                    outline_d="M10 10 L12 10 L12 14 L16 10 L19 10 L14 15 L19 20 L16 20 "
                    "L12 16 L12 20 L10 20 Z",
                )
            ],
            [line],
        )
    )
    fill = _layer("F", "fill", line_interval_mm=1.0, overscan_mm=2.0, angle_deg=30.0)
    cases.append(
        _case(
            "fill",
            [
                _rect(6, "F", 10, 10, 20, 12),
                EllipseShape(id=_uid(7), layer_id="F", rx=6, ry=6, transform=translate(50, 16)),
            ],
            [fill],
        )
    )
    store = AssetStore()
    grad = (np.arange(32, dtype=np.uint16).reshape(4, 8) * 8).astype(np.uint8)
    sha = store.put(_png(grad))
    img = _layer("I", "image", line_interval_mm=0.5, overscan_mm=1.0, dither="floyd_steinberg")
    cases.append(
        _case(
            "raster",
            [
                ImageShape(
                    id=_uid(8),
                    layer_id="I",
                    asset=sha,
                    w_mm=8,
                    h_mm=4,
                    transform=translate(10, 10),
                )
            ],
            [img],
            assets=store,
        )
    )
    rot = RotarySettings(
        enabled=True,
        steps_per_rev=1600,
        roller_diameter_mm=20,
        object_diameter_mm=60,
        y_scale=1.37,
        calibrated=True,
    )
    cases.append(
        _case(
            "rotary",
            [_rect(9, "L", 5, 5, 20, 30, 2)],
            [line],
            rotary=rot,
            ctx=lambda m: JobContext("absolute", None, rot, m),
        )
    )
    reg = compose(translate(30.0, 20.0), rotate_deg(5.0))
    cases.append(
        _case(
            "registration",
            [_rect(10, "L", 0, 0, 25, 15)],
            [line],
            job=JobSettings(registration=reg, registration_wco=(0.0, 0.0)),
        )
    )
    cases.append(
        _case(
            "user_origin",
            [_rect(11, "L", 100, 80, 40, 20)],
            [line],
            job=JobSettings(origin_mode="user_origin", anchor="mc"),
        )
    )
    cases.append(
        _case(
            "current_position",
            [_rect(12, "L", 100, 80, 40, 20)],
            [line],
            job=JobSettings(origin_mode="current_position", anchor="bl"),
            ctx=lambda m: JobContext("current_position", Pt(25.0, 40.0), None, m),
        )
    )
    outer = _rect(13, "C", 5, 5, 40, 30, 4)
    inner = EllipseShape(id=_uid(14), layer_id="C", rx=6, ry=6, transform=translate(25, 20))
    cases.append(
        _case(
            "multi",
            [
                _rect(15, "E", 10, 10, 20, 10),
                outer,
                inner,
                PathShape(id=_uid(16), layer_id="M", d="M0 0 L50 0"),
            ],
            [
                _layer("E", "fill", air_assist=True, line_interval_mm=2.0, overscan_mm=1.0),
                _layer("C", "line", passes=2, air_assist=True, speed_mm_min=300.0),
                _layer("M", "line", laser_on="M3", power_max_pct=5.0),
            ],
            machine=_machine(air="M8"),
        )
    )
    return cases


def gcode_text(case: Case) -> str:
    plan = apply_job_transforms(plan_job(case.doc, case.assets, case.machine), case.doc, case.ctx)
    opt = EmitOptions.from_machine(case.machine)
    return "".join(f"{ln}\n" for ln in emit_gcode(plan, opt))


def bed_rect(machine: MachineProfile) -> Rect:
    return Rect(0.0, 0.0, machine.bed_w_mm, machine.bed_h_mm)


def _kerf_matches(case: Case, path: Path) -> bool:
    """The .kerf zip bytes may differ with the zlib build, so compare the content."""
    try:
        doc, assets = load_project(path)
    except Exception:  # any load failure means a stale file
        return False
    return (
        doc == case.doc
        and list(assets) == list(case.assets)
        and all(assets.bytes(s) == case.assets.bytes(s) for s in case.assets)
    )


def _write_kerf(case: Case, path: Path) -> None:
    save_project(case.doc, case.assets, path)


def main(argv: Sequence[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Regenerate golden projects and G-code.")
    ap.add_argument("--accept", action="store_true", help="write the files (default: diff only)")
    ap.add_argument("--dir", type=Path, default=GOLDEN_DIR, help="golden directory")
    args = ap.parse_args(argv)
    out_dir: Path = args.dir
    cases = build_cases()
    dirty = 0
    for case in cases:
        nc = out_dir / f"{case.name}.nc"
        kerf = out_dir / f"{case.name}.kerf"
        new = gcode_text(case)
        old = nc.read_text() if nc.is_file() else None
        if old != new:
            dirty += 1
            if args.accept:
                diff: Iterator[str] = iter(())
            else:
                diff = difflib.unified_diff(
                    (old or "").splitlines(keepends=True),
                    new.splitlines(keepends=True),
                    f"a/{nc.name}" if old is not None else "/dev/null",
                    f"b/{nc.name}",
                )
            sys.stdout.write(f"== {case.name}.nc {'changed' if old is not None else 'missing'}\n")
            sys.stdout.writelines(diff)
        if not (kerf.is_file() and _kerf_matches(case, kerf)):
            dirty += 1
            sys.stdout.write(f"== {case.name}.kerf {'stale' if kerf.is_file() else 'missing'}\n")
        if args.accept:
            out_dir.mkdir(parents=True, exist_ok=True)
            if old != new:
                nc.write_text(new, newline="\n")
            if not (kerf.is_file() and _kerf_matches(case, kerf)):
                _write_kerf(case, kerf)
    if args.accept:
        sys.stdout.write(f"accepted {len(cases)} golden projects in {out_dir.name}\n")
        return 0
    if dirty:
        sys.stdout.write(f"{dirty} file(s) differ; review, then rerun with --accept\n")
        return 1
    sys.stdout.write("golden files are current\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
