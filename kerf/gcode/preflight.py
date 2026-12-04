"""Pre-run checks: sole owner of every issue code (plan 4.3, A2, A3, A4, A6, A10, A13)."""

from __future__ import annotations

import math
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Literal

from kerf.core.document import Document
from kerf.core.geometry import Pt, Rect
from kerf.core.machine import Fixture, MachineProfile
from kerf.gcode.emit import EmitOptions, emit_gcode
from kerf.grbl.protocol import MachineState
from kerf.plan.job import JobContext, JobPlan

_EPS = 1e-6
_BANDWIDTH_FRACTION = 0.8


@dataclass(frozen=True)
class PreflightIssue:
    code: str
    severity: Literal["block", "warn"]
    message: str


@dataclass(frozen=True)
class LiveMachineFacts:
    settings: Mapping[int, str]  # last `$$` snapshot
    state: MachineState
    wpos: Pt | None
    safety_ack: bool
    # Optional live facts. The defaults are the unconfirmed / unknown case.
    origin_confirmed: bool = False  # operator confirmed the work origin this session (A3)
    wco: Pt | None = None  # work coordinate offset now, for REGISTRATION_STALE (A4)
    recipe_verified: Callable[[int], bool] | None = None  # recipe id -> verified (A2)


def _setting(settings: Mapping[int, str], n: int) -> float | None:
    raw = settings.get(n)
    if raw is None:
        return None
    try:
        v = float(raw.strip())
    except ValueError:
        return None
    return v if math.isfinite(v) else None


def _outside(r: Rect, bed: Rect, check_y: bool) -> bool:
    if r.x0 < bed.x0 - _EPS or r.x1 > bed.x1 + _EPS:
        return True
    return check_y and (r.y0 < bed.y0 - _EPS or r.y1 > bed.y1 + _EPS)


def _stream_bytes(plan: JobPlan, machine: MachineProfile) -> int:
    opt = EmitOptions(s_max=machine.s_max, air=machine.air, header_comment=False)
    return sum(len(ln) + 1 for ln in emit_gcode(plan, opt))  # A22: newline counts


def preflight(
    plan: JobPlan,
    doc: Document,
    ctx: JobContext,
    machine: MachineProfile,
    fixture: Fixture | None,
    live: LiveMachineFacts,
) -> list[PreflightIssue]:
    """Return every issue for running ``plan`` now; any ``block`` forbids the run."""
    out: list[PreflightIssue] = []

    def block(code: str, msg: str) -> None:
        out.append(PreflightIssue(code, "block", msg))

    def warn(code: str, msg: str) -> None:
        out.append(PreflightIssue(code, "warn", msg))

    rot = ctx.rotary if ctx.rotary is not None and ctx.rotary.enabled else None
    s = live.settings

    # machine state and GRBL settings
    if live.state is MachineState.ALARM:
        block("ALARM_STATE", "the controller is in ALARM; unlock or home it first")
    elif live.state is not MachineState.IDLE:
        block("NOT_IDLE", f"the controller is {live.state.value}, not Idle")
    if _setting(s, 32) != 1:
        block("LASER_MODE_OFF", "$32 (laser mode) must be 1")
    smax = _setting(s, 30)
    if smax != machine.s_max:
        block(
            "S_MAX_MISMATCH",
            f"$30 is {s.get(30, 'unknown')} but the profile s_max is {machine.s_max}",
        )
    if rot is not None and _setting(s, 22) == 1:
        block("ROTARY_HOMING_ENABLED", "$22 homing is on; the rotary cannot be homed")
    if not live.safety_ack:
        block("NO_SAFETY_ACK", "the session safety acknowledgement is not set")

    # position and bounds
    if ctx.origin_mode == "current_position" and ctx.current_wpos is None:
        block("CURRENT_POS_UNKNOWN", "current-position origin needs the machine position")
    bed = Rect(0.0, 0.0, machine.bed_w_mm, machine.bed_h_mm)
    if plan.travel_bounds is not None and _outside(plan.travel_bounds, bed, rot is None):
        block("OUT_OF_BED", "the job, including overscan, extends beyond the bed")
    if not machine.has_homing and not live.origin_confirmed:
        warn("BOUNDS_UNVERIFIED", "the work origin has not been confirmed at the bed corner")
    reg_wco = doc.job.registration_wco
    if (
        doc.job.registration is not None
        and reg_wco is not None
        and live.wco is not None
        and (abs(live.wco.x - reg_wco[0]) > _EPS or abs(live.wco.y - reg_wco[1]) > _EPS)
    ):
        block("REGISTRATION_STALE", "the work offset changed since the registration was captured")

    # rotary
    if rot is not None and plan.bounds is not None:
        height = plan.bounds.height / abs(rot.y_scale)
        if height > math.pi * rot.object_diameter_mm + _EPS:
            warn("OVER_CIRCUMFERENCE", "the design is taller than the object circumference")
    if plan.feed_clamped:
        warn("FEED_CLAMPED", "a rotary feed was limited to the machine's axis rate")

    # fixture, recipes, laser and air
    if fixture is not None and plan.bounds is not None:
        fr = Rect(
            fixture.x_mm, fixture.y_mm, fixture.x_mm + fixture.w_mm, fixture.y_mm + fixture.h_mm
        )
        b = plan.bounds
        if b.x0 < fr.x0 - _EPS or b.y0 < fr.y0 - _EPS or b.x1 > fr.x1 + _EPS or b.y1 > fr.y1 + _EPS:
            warn("FIXTURE_OUTSIDE", "the job extends outside the fixture")
    if live.recipe_verified is not None:
        seen: set[int] = set()
        for layer in doc.layers:
            rid = layer.material_recipe_id
            if layer.output and rid is not None and rid not in seen:
                seen.add(rid)
                if not live.recipe_verified(rid):
                    warn("UNVERIFIED_RECIPE", f"layer {layer.name!r} uses an unverified recipe")
    if any(tp.laser_on == "M3" for tp in plan.toolpaths):
        warn("CONSTANT_POWER", "an M3 layer burns at constant power; confirm before running")
    if machine.air == "manual" and any(tp.air for tp in plan.toolpaths):
        warn("AIR_MANUAL_REMINDER", "turn the air assist on by hand before starting")
    if plan.toolpaths and plan.est_seconds > 0:
        rate = _stream_bytes(plan, machine) / plan.est_seconds
        if rate > _BANDWIDTH_FRACTION * machine.baud / 10:
            warn("BANDWIDTH", f"the program needs {rate:.0f} B/s; the link carries less")
    return out
