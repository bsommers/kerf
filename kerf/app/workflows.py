"""Workflows that build documents: the material test grid (W-01), rotary calibration."""

from __future__ import annotations

import math
from collections.abc import Sequence
from datetime import UTC, datetime
from uuid import UUID, uuid4

from kerf.app.services import JobOptions, JobService, RunningJob
from kerf.core.assets import AssetStore
from kerf.core.document import (
    CutSettings,
    Document,
    Layer,
    RectShape,
    RotarySettings,
    Shape,
    TextShape,
)
from kerf.core.errors import KerfError
from kerf.core.machine import MachineProfile, RotaryHardware
from kerf.plan.rotary import calibrated_y_scale, initial_y_scale, rotary_test_doc

MAX_CELLS = 400
LABEL_LAYER = "labels"
LABEL_POWER_PCT = 5.0
LABEL_SPEED = 3000.0
_COLORS = ("#e6194b", "#3cb44b", "#4363d8", "#f58231", "#911eb4", "#008080", "#9a6324", "#800000")

# Seven-segment strokes in a unit box (0..1 wide, 0..2 tall); y grows upward.
_SEGS: dict[str, tuple[tuple[float, float, float, float], ...]] = {
    "a": ((0, 2, 1, 2),),
    "b": ((1, 1, 1, 2),),
    "c": ((1, 0, 1, 1),),
    "d": ((0, 0, 1, 0),),
    "e": ((0, 0, 0, 1),),
    "f": ((0, 1, 0, 2),),
    "g": ((0, 1, 1, 1),),
}
_DIGITS = {
    "0": "abcdef", "1": "bc", "2": "abged", "3": "abgcd", "4": "fgbc",
    "5": "afgcd", "6": "afgedc", "7": "abc", "8": "abcdefg", "9": "abcdfg",
}  # fmt: skip


class WorkflowError(KerfError):
    """A workflow was given values it cannot use."""


def parse_range(text: str) -> list[float]:
    """Parse ``MIN:MAX:STEP`` (inclusive)."""
    parts = text.split(":")
    if len(parts) != 3:
        raise WorkflowError(f"range {text!r} must be MIN:MAX:STEP")
    try:
        lo, hi, step = (float(p) for p in parts)
    except ValueError as exc:
        raise WorkflowError(f"range {text!r} has a non-numeric part") from exc
    return frange(lo, hi, step)


def frange(lo: float, hi: float, step: float) -> list[float]:
    if not all(math.isfinite(v) for v in (lo, hi, step)):
        raise WorkflowError("range values must be finite")
    if step <= 0:
        raise WorkflowError("range STEP must be > 0")
    if lo > hi:
        raise WorkflowError(f"range MIN {lo:g} is above MAX {hi:g}")
    n = math.floor((hi - lo) / step + 1e-9)
    if n + 1 > MAX_CELLS:
        raise WorkflowError(f"range has more than {MAX_CELLS} values")
    return [round(lo + i * step, 9) for i in range(n + 1)]


def _label_path(text: str, h: float, x0: float, y0: float) -> str:
    """Stroke outline (open subpaths) for ``text`` with digit height ``h`` mm at (x0, y0)."""
    s = h / 2.0
    w = 0.6 * h
    gap = 0.4 * w
    d: list[str] = []
    x = x0
    for ch in text:
        if ch == ".":
            d.append(f"M {x:.3f} {y0:.3f} L {x + 0.02:.3f} {y0:.3f}")
            x += 0.5 * w
            continue
        for seg in _DIGITS.get(ch, ""):
            for ax, ay, bx, by in _SEGS[seg]:
                d.append(
                    f"M {x + ax * w:.3f} {y0 + ay * s:.3f} L {x + bx * w:.3f} {y0 + by * s:.3f}"
                )
        x += w + gap
    return " ".join(d) or f"M {x0:.3f} {y0:.3f} L {x0:.3f} {y0:.3f}"


def _fmt(v: float) -> str:
    return f"{v:g}"


def _label(uid: UUID, text: str, h: float, x: float, y: float) -> TextShape:
    return TextShape(
        id=uid,
        layer_id=LABEL_LAYER,
        text=text,
        font_family="kerf-stroke",
        font_style="Regular",
        size_mm=h,
        align="left",
        outline_d=_label_path(text, h, x, y),
    )


def make_testgrid(
    powers: Sequence[float],
    speeds: Sequence[float],
    cell_mm: float,
    gap_mm: float,
    *,
    interval_mm: float = 0.1,
    now: datetime | None = None,
) -> Document:
    """Power (rows) by speed (columns) grid of filled squares, one layer per cell.

    Labels (power % per row, speed mm/min per column) are text on their own low-power layer.
    """
    if not powers or not speeds:
        raise WorkflowError("need at least one power and one speed")
    if len(powers) * len(speeds) > MAX_CELLS:
        raise WorkflowError(f"grid is larger than {MAX_CELLS} cells")
    if not (math.isfinite(cell_mm) and cell_mm > 0 and math.isfinite(gap_mm) and gap_mm >= 0):
        raise WorkflowError("cell size must be > 0 and gap >= 0")
    layers: list[Layer] = []
    shapes: list[Shape] = []
    label_h = min(3.0, max(1.5, cell_mm / 3.0))
    margin_x = 4.0 * (0.6 * label_h + 0.4 * 0.6 * label_h) + 2.0  # room for "100" plus a gap
    margin_y = label_h + 2.0
    n = 0
    try:
        for i, p in enumerate(powers):
            for j, s in enumerate(speeds):
                n += 1
                lid = f"cell-{i + 1}-{j + 1}"
                st = CutSettings(
                    speed_mm_min=s, power_max_pct=p, line_interval_mm=interval_mm, passes=1
                )
                layers.append(
                    Layer(
                        id=lid,
                        name=f"{_fmt(p)}% @ {_fmt(s)}",
                        color=_COLORS[n % len(_COLORS)],
                        mode="fill",
                        settings=st,
                    )
                )
                x = margin_x + j * (cell_mm + gap_mm)
                y = margin_y + i * (cell_mm + gap_mm)
                shapes.append(
                    RectShape(
                        id=uuid4(), layer_id=lid, w=cell_mm, h=cell_mm, transform=(1, 0, 0, 1, x, y)
                    )
                )
        labels = Layer(
            id=LABEL_LAYER,
            name="labels",
            color="#000000",
            mode="line",
            settings=CutSettings(speed_mm_min=LABEL_SPEED, power_max_pct=LABEL_POWER_PCT),
        )
        for i, p in enumerate(powers):
            y = margin_y + i * (cell_mm + gap_mm) + (cell_mm - label_h) / 2
            shapes.append(_label(uuid4(), _fmt(p), label_h, 1.0, y))
        for j, s in enumerate(speeds):
            x = margin_x + j * (cell_mm + gap_mm)
            shapes.append(_label(uuid4(), _fmt(s), label_h, x, 1.0))
        layers.append(labels)
        stamp = now or datetime.now(UTC)
        return Document(
            id=uuid4(),
            name="Material test grid",
            shapes=shapes,
            layers=layers,
            created_at=stamp,
            modified_at=stamp,
        )
    except ValueError as exc:  # pydantic ValidationError is a ValueError
        raise WorkflowError(f"invalid test grid values: {_first_line(exc)}") from exc


def _first_line(exc: Exception) -> str:
    return str(exc).splitlines()[0] if str(exc) else type(exc).__name__


# --------------------------------------------------------------------------- rotary (Task 20)
DEFAULT_Y_STEPS_PER_MM = 80.0  # GRBL's $101 default, used when the machine was not probed
DEFAULT_OBJECT_DIAMETER_MM = 60.0
CALIBRATION_LENGTH_MM = 100.0
CALIBRATION_X_MM = 10.0


def y_steps_per_mm(machine: MachineProfile) -> float:
    """The controller's ``$101`` from the probed settings, else the GRBL default."""
    raw = (machine.probed or {}).get(101)
    try:
        v = float(raw) if raw is not None else DEFAULT_Y_STEPS_PER_MM
    except ValueError:
        return DEFAULT_Y_STEPS_PER_MM
    return v if v > 0 else DEFAULT_Y_STEPS_PER_MM


def rotary_from_hardware(
    machine: MachineProfile,
    hardware: RotaryHardware,
    object_diameter_mm: float = DEFAULT_OBJECT_DIAMETER_MM,
    *,
    enabled: bool = True,
    y_invert: bool = False,
) -> RotarySettings:
    """Rotary settings with steps and roller pre-filled from ``hardware``; uncalibrated."""
    try:
        return RotarySettings(
            enabled=enabled,
            steps_per_rev=hardware.steps_per_rev,
            roller_diameter_mm=hardware.roller_diameter_mm,
            object_diameter_mm=object_diameter_mm,
            y_scale=initial_y_scale(
                hardware.steps_per_rev, hardware.roller_diameter_mm, y_steps_per_mm(machine)
            ),
            y_invert=y_invert,
            calibrated=False,
        )
    except ValueError as exc:
        raise WorkflowError(f"invalid rotary values: {_first_line(exc)}") from exc


def circumference_mm(rot: RotarySettings) -> float:
    """The wrap height: the object's circumference in surface mm."""
    return math.pi * rot.object_diameter_mm


def with_object_diameter(rot: RotarySettings, object_diameter_mm: float) -> RotarySettings:
    try:
        return RotarySettings.model_validate(
            {**rot.model_dump(), "object_diameter_mm": object_diameter_mm}
        )
    except ValueError as exc:
        raise WorkflowError(f"invalid object diameter: {_first_line(exc)}") from exc


def calibration_document(rot: RotarySettings, length_mm: float = CALIBRATION_LENGTH_MM) -> Document:
    """``rotary_test_doc`` carrying ``rot`` (enabled), so the job is scaled like a real one."""
    try:
        doc = rotary_test_doc(length_mm)
    except ValueError as exc:
        raise WorkflowError(str(exc)) from exc
    # The test line's end ticks reach X = -5; move it inside the bed so absolute origin is legal.
    shift = (1.0, 0.0, 0.0, 1.0, CALIBRATION_X_MM, 0.0)
    shapes = [sh.model_copy(update={"transform": shift}) for sh in doc.shapes]
    return doc.model_copy(
        update={"shapes": shapes, "rotary": rot.model_copy(update={"enabled": True})}
    )


def burn_calibration(
    jobs: JobService,
    rot: RotarySettings,
    *,
    length_mm: float = CALIBRATION_LENGTH_MM,
    confirm_safety: bool,
) -> RunningJob:
    """Burn the calibration line through ``JobService.start`` (preflight and ack gate apply)."""
    doc = calibration_document(rot, length_mm)
    return jobs.start(doc, AssetStore(), JobOptions(), confirm_safety=confirm_safety)


def apply_calibration(
    rot: RotarySettings, measured_mm: float, commanded_mm: float = CALIBRATION_LENGTH_MM
) -> RotarySettings:
    """Store the corrected ``y_scale`` and mark the rotary calibrated."""
    try:
        scale = calibrated_y_scale(rot.y_scale, commanded_mm, measured_mm)
    except ValueError as exc:
        raise WorkflowError(str(exc)) from exc
    return rot.model_copy(update={"y_scale": scale, "calibrated": True})


# ------------------------------------------------------------ interval test and merge (Task 23)
def make_interval_test(
    intervals: Sequence[float],
    speed_mm_min: float,
    power_pct: float,
    cell_mm: float,
    gap_mm: float,
    *,
    now: datetime | None = None,
) -> Document:
    """A row of filled squares, one per scanline spacing (mm), labelled with the spacing."""
    if not intervals:
        raise WorkflowError("need at least one line interval")
    if len(intervals) > MAX_CELLS:
        raise WorkflowError(f"more than {MAX_CELLS} intervals")
    if not (math.isfinite(cell_mm) and cell_mm > 0 and math.isfinite(gap_mm) and gap_mm >= 0):
        raise WorkflowError("cell size must be > 0 and gap >= 0")
    label_h = min(3.0, max(1.5, cell_mm / 3.0))
    margin_y = label_h + 2.0
    layers: list[Layer] = []
    shapes: list[Shape] = []
    try:
        for j, iv in enumerate(intervals):
            lid = f"interval-{j + 1}"
            st = CutSettings(
                speed_mm_min=speed_mm_min, power_max_pct=power_pct, line_interval_mm=iv, passes=1
            )
            layers.append(
                Layer(
                    id=lid,
                    name=f"{_fmt(iv)} mm",
                    color=_COLORS[(j + 1) % len(_COLORS)],
                    mode="fill",
                    settings=st,
                )
            )
            x = 1.0 + j * (cell_mm + gap_mm)
            shapes.append(
                RectShape(
                    id=uuid4(),
                    layer_id=lid,
                    w=cell_mm,
                    h=cell_mm,
                    transform=(1, 0, 0, 1, x, margin_y),
                )
            )
            shapes.append(_label(uuid4(), _fmt(iv), label_h, x, 1.0))
        layers.append(
            Layer(
                id=LABEL_LAYER,
                name="labels",
                color="#000000",
                mode="line",
                settings=CutSettings(speed_mm_min=LABEL_SPEED, power_max_pct=LABEL_POWER_PCT),
            )
        )
        stamp = now or datetime.now(UTC)
        return Document(
            id=uuid4(),
            name="Line interval test",
            shapes=shapes,
            layers=layers,
            created_at=stamp,
            modified_at=stamp,
        )
    except ValueError as exc:
        raise WorkflowError(f"invalid interval test values: {_first_line(exc)}") from exc


def engrave_then_cut(doc: Document) -> Document:
    """Order layers so engraving (fill, image) runs before cutting (line); stable otherwise.

    The cut moves the material, so everything engraved first stays registered.
    """
    layers = sorted(doc.layers, key=lambda la: 1 if la.mode == "line" else 0)
    if [la.id for la in layers] == [la.id for la in doc.layers]:
        return doc
    return doc.model_copy(update={"layers": layers})


def merge_generated(
    existing: Document, generated: Document, dx_mm: float = 0.0, dy_mm: float = 0.0
) -> tuple[list[Layer], list[Shape]]:
    """Layers and shapes of ``generated`` ready to add to ``existing``: layer ids made unique
    (shapes follow), colliding shape ids renewed, everything shifted by (dx, dy) mm."""
    taken = {la.id for la in existing.layers}
    rename: dict[str, str] = {}
    layers: list[Layer] = []
    for la in generated.layers:
        new_id, n = la.id, 1
        while new_id in taken:
            n += 1
            new_id = f"{la.id}-{n}"
        taken.add(new_id)
        rename[la.id] = new_id
        layers.append(la if new_id == la.id else la.model_copy(update={"id": new_id}))
    used = {s.id for s in existing.shapes}
    shapes: list[Shape] = []
    for sh in generated.shapes:
        a, b, c, d, e, f = sh.transform
        update: dict[str, object] = {
            "layer_id": rename.get(sh.layer_id, sh.layer_id),
            "transform": (a, b, c, d, e + dx_mm, f + dy_mm),
        }
        if sh.id in used:
            update["id"] = uuid4()
        shapes.append(sh.model_copy(update=update))
    return layers, shapes
