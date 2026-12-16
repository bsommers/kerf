"""Command registry (plan 4.7): every capability is registered once; CLI and GUI bind to it."""

from __future__ import annotations

import dataclasses
import json
import sys
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from pydantic import BaseModel, ConfigDict, ValidationError

from kerf.app.batch import BatchRunner, load_batch
from kerf.app.context import AppContext
from kerf.app.services import (
    JobOptions,
    JobService,
    MachineSession,
    UsageError,
    check_offline,
    emit_lines,
    plan_and_transform,
    resolve_port,
    sigint_flag,
    wait_future,
    wait_job,
)
from kerf.app.workflows import make_testgrid, parse_range
from kerf.core.assets import AssetStore
from kerf.core.atomic import atomic_write
from kerf.core.config import ConfigError, LayerPreset, PresetLibrary
from kerf.core.errors import KerfError, SafetyAckRequired
from kerf.core.geometry import Affine, Pt, Rect
from kerf.core.machine import MachineProfile
from kerf.core.project import load_project, save_project
from kerf.core.units import Unit, format_length, parse_length
from kerf.grbl.controller import Controller, ControllerState
from kerf.grbl.transport import open_transport
from kerf.registration.fit import RegistrationError, fit_points
from kerf.registration.points import read_points

Surface = frozenset[str]
GUI: Surface = frozenset({"gui"})
BOTH: Surface = frozenset({"gui", "cli"})
INTERRUPTED = 130


@dataclass
class Result:
    """What a handler returns: JSON-able ``data``, human ``text`` and stderr ``notes``."""

    data: dict[str, Any] = field(default_factory=dict)
    text: str = ""
    exit_code: int = 0
    notes: list[str] = field(default_factory=list)
    informational: bool = True  # False: ``text`` is the requested output and survives --quiet


class Params(BaseModel):
    model_config = ConfigDict(extra="forbid", arbitrary_types_allowed=True)


@dataclass(frozen=True)
class Command:
    id: str
    title: str
    params: type[BaseModel]
    handler: Callable[[AppContext, Any], Result]
    shortcut: str | None
    cli: str | None
    fires_laser: bool
    surfaces: Surface = GUI


REGISTRY: dict[str, Command] = {}


def register(
    cid: str,
    title: str,
    params: type[BaseModel],
    handler: Callable[[AppContext, Any], Result],
    *,
    shortcut: str | None = None,
    cli: str | None = None,
    fires_laser: bool = False,
) -> None:
    if cid in REGISTRY:
        raise ValueError(f"command {cid!r} registered twice")
    REGISTRY[cid] = Command(
        cid, title, params, handler, shortcut, cli, fires_laser, BOTH if cli else GUI
    )


# ----------------------------------------------------------------------------- helpers


def parse_point(text: str, unit: Unit) -> Pt:
    parts = text.split(",")
    if len(parts) != 2:
        raise UsageError(f"point {text!r} must be X,Y")
    return Pt(parse_length(parts[0], unit), parse_length(parts[1], unit))


def load_registration(path: Path) -> tuple[Affine, dict[str, float | str]]:
    try:
        design, machine, mode = read_points(path)
        fit = fit_points(design, machine, mode)
    except RegistrationError as exc:
        raise KerfError(f"registration points {Path(path).name}: {exc}") from exc
    info: dict[str, float | str] = {
        "mode": fit.mode,
        "residual_rms_mm": fit.residual_rms_mm,
        "max_err_mm": fit.max_err_mm,
    }
    return fit.transform, info


def job_options(
    ctx: AppContext,
    origin: str | None,
    anchor: str | None,
    offset: str | None,
    register_path: Path | None,
) -> JobOptions:
    off = parse_point(offset, ctx.unit()) if offset is not None else None
    reg = load_registration(register_path)[0] if register_path is not None else None
    return JobOptions(origin_mode=origin, anchor=anchor, offset=off, registration=reg)


def _dump_json(data: object) -> str:
    return json.dumps(data, indent=2, sort_keys=True, default=str)


def _issue_rows(issues: Any) -> list[dict[str, str]]:
    return [{"code": i.code, "severity": i.severity, "message": i.message} for i in issues]


def _warn_notes(issues: Any) -> list[str]:
    return [f"{i.severity}: {i.code}: {i.message}" for i in issues if i.severity != "block"]


def _settle(controller: Controller, timeout: float = 8.0) -> None:
    end = time.monotonic() + timeout
    done = (ControllerState.READY, ControllerState.ALARM, ControllerState.DISCONNECTED)
    while controller.state not in done and time.monotonic() < end:
        time.sleep(0.02)


def _session(ctx: AppContext) -> MachineSession:
    machine = ctx.machine_profile()
    return MachineSession(ctx, resolve_port(ctx), machine)


def _require_confirm(confirm: bool, what: str) -> None:
    if not confirm:
        raise SafetyAckRequired(f"{what} fires the laser: pass --confirm-safety; nothing was sent")


def _interrupted(session: MachineSession, what: str) -> Result:
    session.controller.stop()
    _settle(session.controller)
    return Result(
        {"ok": False, "interrupted": True},
        f"interrupted: {what} stopped and the laser is off",
        INTERRUPTED,
    )


# ------------------------------------------------------------------------ gcode / preview


class GcodeParams(Params):
    project: Path
    output: Path | None = None
    origin: str | None = None
    anchor: str | None = None
    offset: str | None = None
    register_points: Path | None = None


def _gcode(ctx: AppContext, p: GcodeParams) -> Result:
    opts = job_options(ctx, p.origin, p.anchor, p.offset, p.register_points)
    machine = ctx.machine_profile()
    doc, assets = load_project(p.project)
    _, plan, _ = plan_and_transform(doc, assets, machine, opts, None)
    lines = emit_lines(plan, machine)
    text = "\n".join(lines) + "\n"
    warns = [f"{w.code}: {w.message}" for w in plan.warnings]
    if p.output is None:
        return Result({"lines": len(lines), "gcode": text}, text.rstrip("\n"), notes=warns,
                      informational=False)  # fmt: skip
    atomic_write(p.output, text.encode("utf-8"))
    return Result(
        {"lines": len(lines), "output": str(p.output), "est_seconds": plan.est_seconds},
        f"wrote {len(lines)} lines to {p.output}",
        notes=warns,
    )


class PreviewParams(Params):
    project: Path
    output: Path | None = None
    px_per_mm: float = 2.0


def _preview(ctx: AppContext, p: PreviewParams) -> Result:
    if not 0.01 <= p.px_per_mm <= 50:
        raise KerfError("--px-per-mm must be between 0.01 and 50")
    machine = ctx.machine_profile()
    doc, assets = load_project(p.project)
    _, plan, _ = plan_and_transform(doc, assets, machine, JobOptions(), None)
    lines = emit_lines(plan, machine)
    from kerf.gcode.parse import parse_gcode
    from kerf.gcode.render import render_preview

    rot = doc.rotary
    y_scale = rot.y_scale if rot is not None and rot.enabled else 1.0
    # Drawn from the emitted G-code (D4); rotary Y is shown as surface mm (A11).
    moves = list(parse_gcode(lines, y_scale=y_scale))
    img = render_preview(moves, Rect(0.0, 0.0, machine.bed_w_mm, machine.bed_h_mm), p.px_per_mm)
    out = p.output or Path(f"{p.project.stem}.png")
    img.save(out, format="PNG")
    return Result(
        {"output": str(out), "width_px": img.size[0], "height_px": img.size[1]},
        f"wrote {out} ({img.size[0]} x {img.size[1]} px)",
    )


class CheckParams(Params):
    project: Path


def _check(ctx: AppContext, p: CheckParams) -> Result:
    machine = ctx.machine_profile()
    doc, assets = load_project(p.project)
    prepared = check_offline(ctx, doc, assets, machine, JobOptions())
    rows = _issue_rows(prepared.issues)
    blocks = [r for r in rows if r["severity"] == "block"]
    plan = prepared.plan
    unit = ctx.unit()
    data: dict[str, Any] = {
        "ok": not blocks,
        "issues": rows,
        "planner_warnings": [{"code": w.code, "message": w.message} for w in plan.warnings],
        "est_seconds": plan.est_seconds,
        "bounds": None
        if plan.bounds is None
        else [plan.bounds.x0, plan.bounds.y0, plan.bounds.x1, plan.bounds.y1],
    }
    text_lines = [f"{r['severity'].upper()} {r['code']}: {r['message']}" for r in rows]
    text_lines += [f"WARN {w.code}: {w.message}" for w in plan.warnings]
    if plan.bounds is not None:
        b = plan.bounds
        text_lines.append(
            f"job area {format_length(b.width, unit)} x {format_length(b.height, unit)}, "
            f"about {plan.est_seconds:.0f} s"
        )
    text_lines.append("preflight: BLOCKED" if blocks else "preflight: ok")
    return Result(data, "\n".join(text_lines), 3 if blocks else 0, informational=False)


# ------------------------------------------------------------------------ machine


class NoParams(Params):
    pass


class PortsParams(Params):
    pass


def _ports(ctx: AppContext, _p: PortsParams) -> Result:
    ports = ctx.list_ports()
    rows = [
        {"device": x.device, "description": x.description, "vid": x.vid, "pid": x.pid}
        for x in ports
    ]
    text = "\n".join(f"{x.device}\t{x.description}" for x in ports) or "no serial ports found"
    return Result({"ports": rows}, text, informational=False)


class ProbeParams(Params):
    output: Path | None = None


def _probe(ctx: AppContext, p: ProbeParams) -> Result:
    with _session(ctx) as ms:
        ctrl = ms.controller
        settings = {str(k): v for k, v in sorted(ctrl.settings().items())}
        data: dict[str, Any] = {
            "banner": ms.log.banner,
            "settings": settings,
            "build_info": list(ms.log.build_info),
        }
    body = _dump_json(data) + "\n"
    if p.output is None:
        return Result(data, body.rstrip("\n"), informational=False)
    atomic_write(p.output, body.encode("utf-8"))
    return Result({**data, "output": str(p.output)}, f"wrote machine probe to {p.output}")


def _home(ctx: AppContext, _p: NoParams) -> Result:
    with _session(ctx) as ms:
        wait_future(ms.controller.home(), 180.0)
    return Result({"ok": True}, "homed")


def _unlock(ctx: AppContext, _p: NoParams) -> Result:
    with _session(ctx) as ms:
        wait_future(ms.controller.unlock())
    return Result({"ok": True}, "unlocked")


# ----------------------------------------------------------------- run / frame / batch


class RunParams(Params):
    project: Path
    confirm_safety: bool = False
    origin: str | None = None
    anchor: str | None = None


def _run(ctx: AppContext, p: RunParams) -> Result:
    _require_confirm(p.confirm_safety, "run")
    opts = job_options(ctx, p.origin, p.anchor, None, None)
    with sigint_flag() as stop:
        doc, assets = load_project(p.project)
        with _session(ctx) as ms:
            jobs = JobService(ctx, ms)
            try:
                run = jobs.start(doc, assets, opts, confirm_safety=True, cancelled=stop.is_set)
                wait_job(run.handle, ms.controller, cancelled=stop.is_set)
            except KeyboardInterrupt:
                return _interrupted(ms, "job")
    data = {"ok": True, "lines": run.lines, "est_seconds": run.plan.est_seconds}
    return Result(data, f"job complete ({run.lines} lines)", notes=_warn_notes(run.issues))


class SimulateParams(Params):
    project: Path
    speed: float | None = None
    instant: bool = False
    png: Path | None = None
    px_per_mm: float = 2.0
    origin: str | None = None
    anchor: str | None = None


def _simulate(ctx: AppContext, p: SimulateParams) -> Result:
    from kerf.app import simulator as sim

    try:
        speed = sim.check_speed(p.speed, p.instant)
    except ValueError as exc:
        raise UsageError(str(exc)) from exc
    port = ctx.options.port
    if port is not None and not port.startswith("fake:"):
        raise UsageError(
            "simulate always uses the built-in simulator; drop --port (or use fake://)"
        )
    if p.png is not None:
        if not 0 < p.px_per_mm <= sim.MAX_PNG_PX_PER_MM:
            raise UsageError(
                f"--px-per-mm must be greater than 0 and at most {sim.MAX_PNG_PX_PER_MM:g}"
            )
        if not p.png.resolve().parent.is_dir():
            raise UsageError(f"cannot write {p.png}: the folder does not exist")
    opts = job_options(ctx, p.origin, p.anchor, None, None)
    doc, assets = load_project(p.project)
    machine = ctx.machine_profile()
    fakes: list[Any] = []

    def opener(url: str, baud: int) -> Any:
        fakes.append(open_transport(url, baud))  # always the simulator, whatever ctx would open
        return fakes[-1]

    sctx = dataclasses.replace(ctx, open_transport=opener)
    url = sim.fake_url(speed)
    started = time.monotonic()
    shown = started
    with MachineSession(sctx, url, machine) as ms:
        fake = fakes[0]
        bed = Rect(0.0, 0.0, machine.bed_w_mm, machine.bed_h_mm)
        try:
            rec = sim.TraceRecorder(fake, bed if p.png is not None else None, p.px_per_mm)
        except ValueError as exc:
            raise UsageError(str(exc)) from exc
        jobs = JobService(sctx, ms)
        try:
            run = jobs.start(doc, assets, opts, confirm_safety=True)  # nothing here can fire

            def tick() -> None:
                nonlocal shown
                rec.pull()
                if not ctx.options.quiet and time.monotonic() - shown >= 1.0:
                    shown = time.monotonic()
                    done, total = run.handle.progress()
                    print(f"kerf: simulating: {done}/{total} lines", file=sys.stderr)

            wait_job(run.handle, ms.controller, on_tick=tick)
            end = time.monotonic() + 5.0
            while fake.motion_state() == "Run" and time.monotonic() < end:
                time.sleep(0.01)
            rec.pull()
        except KeyboardInterrupt:
            return _interrupted(ms, "simulation")
    wall = time.monotonic() - started
    st = rec.stats
    data: dict[str, Any] = {
        "ok": True,
        "lines": run.lines,
        "speed": None if speed <= 0 else speed,
        "instant": speed <= 0,
        "machine_seconds": round(fake.motion_seconds, 3),
        "est_seconds": run.plan.est_seconds,
        "wall_seconds": round(wall, 3),
        "burn_mm": round(st.burn_mm, 3),
        "travel_mm": round(st.travel_mm, 3),
        "max_power_pct": round(st.max_power * 100, 1),
        "segments": st.segments,
        "png": None,
    }
    notes = _warn_notes(run.issues)
    if rec.truncated:
        notes.append("warning: the simulator trace overflowed; lengths are incomplete")
    text = [
        f"simulated {run.lines} lines: burn {st.burn_mm:.1f} mm, travel {st.travel_mm:.1f} mm, "
        f"max power {st.max_power * 100:.0f}%",
        f"machine time {fake.motion_seconds:.1f} s, wall time {wall:.1f} s",
    ]
    if p.png is not None:
        atomic_write(p.png, rec.png_bytes())
        data["png"] = str(p.png)
        text.append(f"wrote {p.png}")
    return Result(data, "\n".join(text), notes=notes)


class FrameParams(Params):
    project: Path
    confirm_safety: bool = False
    power: float | None = None


def _frame(ctx: AppContext, p: FrameParams) -> Result:
    _require_confirm(p.confirm_safety, "frame")
    doc, assets = load_project(p.project)
    with _session(ctx) as ms:
        jobs = JobService(ctx, ms)
        try:
            rect, fut = jobs.frame(
                doc, assets, JobOptions(), confirm_safety=True, power_pct=p.power
            )
            wait_future(fut)
        except KeyboardInterrupt:
            return _interrupted(ms, "frame")
    data = {"ok": True, "rect": [rect.x0, rect.y0, rect.x1, rect.y1]}
    return Result(data, f"framed {rect.width:.1f} x {rect.height:.1f} mm")


class BatchParams(Params):
    batchfile: Path
    confirm_safety: bool = False
    resume: bool = False


def _tty_prompt(message: str) -> bool:
    if not sys.stdin.isatty():
        return False  # nobody to confirm: stop at the boundary rather than burn blind
    print(f"{message}\nPress Enter to continue, or type q to stop: ", end="", file=sys.stderr)
    return input().strip().lower() not in {"q", "quit", "stop"}


def _batch(ctx: AppContext, p: BatchParams) -> Result:
    _require_confirm(p.confirm_safety, "batch")
    with sigint_flag() as stop:
        batch = load_batch(p.batchfile)  # validates the file and every project first
        if ctx.options.machine is None:
            ctx.options.machine = batch.machine
        if ctx.options.port is None:
            ctx.options.port = batch.port
        with _session(ctx) as ms:
            runner = BatchRunner(
                p.batchfile,
                JobService(ctx, ms),
                _tty_prompt,
                confirm_safety=True,
                cancelled=stop.is_set,
            )
            try:
                report = runner.run(resume=p.resume)
            except KeyboardInterrupt:
                return _interrupted(ms, "batch")
    data = {
        "ok": not report.aborted,
        "aborted": report.aborted,
        "executed": report.executed,
        "completed": [list(c) for c in report.completed],
    }
    if report.aborted:
        return Result(data, "batch stopped at a copy boundary; use --resume to continue", 1)
    return Result(data, f"batch complete: {report.executed} copies run")


# --------------------------------------------------------------------------- testgrid


class GridParams(Params):
    output: Path
    powers: str = "10:100:10"
    speeds: str = "1000:5000:1000"
    cell: str = "10"
    gap: str = "3"


def _testgrid(ctx: AppContext, p: GridParams) -> Result:
    unit = ctx.unit()
    doc = make_testgrid(
        parse_range(p.powers),
        parse_range(p.speeds),
        parse_length(p.cell, unit),
        parse_length(p.gap, unit),
    )
    save_project(doc, AssetStore(), p.output)
    n = sum(1 for s in doc.shapes if s.kind == "rect")
    return Result({"output": str(p.output), "cells": n}, f"wrote {n}-cell test grid to {p.output}")


# ------------------------------------------------------------------ library commands


class LibraryParams(Params):
    action: str
    args: list[str] = []
    category: str | None = None
    laser: str | None = None
    overwrite: bool = False


def _arity(p: LibraryParams, name: str, n: int) -> list[str]:
    if len(p.args) != n:
        raise UsageError(f"{name} {p.action} takes {n} argument(s), got {len(p.args)}")
    return p.args


def _materials(ctx: AppContext, p: LibraryParams) -> Result:
    if p.action == "list":
        _arity(p, "materials", 0)
        with ctx.materials() as db:
            rows = db.search(category=p.category, laser_profile=p.laser)
        out = [
            {"id": r.id, "name": r.name, "category": r.category, "thickness_mm": r.thickness_mm,
             "notes": r.notes}
            for r in rows
        ]  # fmt: skip
        text = "\n".join(f"{r.id}\t{r.category}\t{r.name}\t{r.thickness_mm:g} mm" for r in rows)
        return Result({"materials": out}, text or "no materials", informational=False)
    if p.action == "show":
        (raw,) = _arity(p, "materials", 1)
        try:
            mid = int(raw)
        except ValueError as exc:
            raise KerfError(f"material id {raw!r} is not an integer") from exc
        laser = p.laser or ctx.options.machine or ctx.prefs().active_machine
        with ctx.materials() as db:
            found = [m for m in db.search() if m.id == mid]
            if not found:
                raise KerfError(f"no material with id {mid}")
            m = found[0]
            recipes = db.recipes(mid, laser)
            rec_rows = [
                {"operation": r.operation, "laser_profile": r.laser_profile,
                 "verified": r.verified, "settings": r.settings.model_dump(mode="json"),
                 "notes": r.notes}
                for r in recipes
            ]  # fmt: skip
        lines = [f"{m.name} ({m.category}, {m.thickness_mm:g} mm)"]
        for r in recipes:
            s = r.settings
            lines.append(
                f"  {r.operation}: speed {s.speed_mm_min:g} mm/min, power {s.power_max_pct:g}%, "
                f"passes {s.passes}{'' if r.verified else ' (unverified starting point)'}"
            )
        if not recipes:
            lines.append(f"  no recipes for laser profile {laser!r}")
        data = {"material": {"id": m.id, "name": m.name, "category": m.category,
                             "thickness_mm": m.thickness_mm, "notes": m.notes},
                "recipes": rec_rows}  # fmt: skip
        return Result(data, "\n".join(lines), informational=False)
    if p.action == "export":
        (dest,) = _arity(p, "materials", 1)
        csv_out = dest.lower().endswith(".csv")
        with ctx.materials() as db:
            (db.export_csv if csv_out else db.export_json)(Path(dest))
        fmt = "csv" if csv_out else "json"
        return Result({"output": dest, "format": fmt}, f"exported materials to {dest} ({fmt})")
    (src,) = _arity(p, "materials", 1)  # import
    with ctx.materials() as db:
        rep = db.import_json(Path(src), overwrite=p.overwrite)
    imp: dict[str, Any] = {"added": rep.added, "updated": rep.updated, "skipped": rep.skipped,
            "errors": list(rep.errors)}  # fmt: skip
    return Result(
        imp,
        f"imported: {rep.added} added, {rep.updated} updated, {rep.skipped} skipped",
        notes=[f"import error: {e}" for e in rep.errors],
    )


def _presets(ctx: AppContext, p: LibraryParams) -> Result:
    store = ctx.config
    if p.action == "list":
        _arity(p, "presets", 0)
        lib = store.load_presets()
        rows = [x.model_dump(mode="json") for x in lib.presets]
        text = "\n".join(f"{x.mode}\t{x.name}" for x in lib.presets) or "no presets"
        return Result({"presets": rows}, text, informational=False)
    if p.action == "show":
        (name,) = _arity(p, "presets", 1)
        found = [x for x in store.load_presets().presets if x.name == name]
        if not found:
            raise ConfigError(f"no preset named {name!r}")
        text = "\n".join(
            f"{x.name} ({x.mode}): speed {x.settings.speed_mm_min:g} mm/min, "
            f"power {x.settings.power_max_pct:g}%, passes {x.settings.passes}"
            for x in found
        )
        return Result({"presets": [x.model_dump(mode="json") for x in found]}, text,
                      informational=False)  # fmt: skip
    if p.action == "export":
        (dest,) = _arity(p, "presets", 1)
        body = store.load_presets().model_dump_json(indent=2) + "\n"
        atomic_write(Path(dest), body.encode("utf-8"))
        return Result({"output": dest}, f"exported presets to {dest}")
    (src,) = _arity(p, "presets", 1)
    try:
        incoming = PresetLibrary.model_validate_json(Path(src).read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError) as exc:
        raise ConfigError(f"cannot read {Path(src).name}: {exc}") from exc
    except ValidationError as exc:
        raise ConfigError(
            f"{Path(src).name}: invalid presets file ({exc.error_count()} errors)"
        ) from exc
    have = {(x.mode, x.name) for x in store.load_presets().presets}
    added = skipped = 0
    for preset in incoming.presets:
        if (preset.mode, preset.name) in have and not p.overwrite:
            skipped += 1
            continue
        if (preset.mode, preset.name) in have:
            store.delete_preset(preset.name, preset.mode)
        store.add_preset(LayerPreset.model_validate(preset.model_dump()))
        added += 1
    return Result(
        {"added": added, "skipped": skipped}, f"imported {added} presets ({skipped} skipped)"
    )


def _machines(ctx: AppContext, p: LibraryParams) -> Result:
    store = ctx.config
    if p.action == "list":
        _arity(p, "machines", 0)
        ms = store.list_machines()
        rows = [{"id": m.id, "name": m.name, "bed_w_mm": m.bed_w_mm, "bed_h_mm": m.bed_h_mm}
                for m in ms]  # fmt: skip
        text = "\n".join(f"{m.id}\t{m.name}\t{m.bed_w_mm:g} x {m.bed_h_mm:g} mm" for m in ms)
        return Result({"machines": rows}, text, informational=False)
    if p.action == "show":
        (mid,) = _arity(p, "machines", 1)
        m = store.get_machine(mid)
        return Result({"machine": m.model_dump(mode="json")}, m.model_dump_json(indent=2),
                      informational=False)  # fmt: skip
    if p.action == "export":
        mid, dest = _arity(p, "machines", 2)
        m = store.get_machine(mid)
        atomic_write(Path(dest), (m.model_dump_json(indent=2) + "\n").encode("utf-8"))
        return Result({"output": dest, "id": mid}, f"exported {mid} to {dest}")
    (src,) = _arity(p, "machines", 1)
    try:
        prof = MachineProfile.model_validate_json(Path(src).read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError) as exc:
        raise ConfigError(f"cannot read {Path(src).name}: {exc}") from exc
    except ValidationError as exc:
        raise ConfigError(
            f"{Path(src).name}: invalid machine profile ({exc.error_count()} errors)"
        ) from exc
    store.save_machine(prof)
    return Result({"id": prof.id}, f"imported machine profile {prof.id}")


# ---------------------------------------------------------------- GUI-only / registration


# ---------------------------------------------------------------------- job server (A28)


class ServerParams(Params):
    action: str
    args: list[str] = []
    bind: str = "127.0.0.1"
    tcp_port: int = 47823
    tcp: bool = False
    token_file: Path | None = None
    name: str | None = None
    origin: str | None = None
    anchor: str | None = None


SERVER_QUESTIONS = (
    ("eyewear", "Are you wearing laser safety eyewear rated for this laser's wavelength?"),
    ("air_assist", "Is air assist on and working?"),
    ("fire_watch", "Will you stay at the machine and watch for fire until the job ends?"),
)


def _ask_safety() -> dict[str, bool]:
    """Ask the three A28 questions on the terminal; anything but ``yes`` refuses (exit 3)."""
    if not sys.stdin.isatty():
        raise SafetyAckRequired(
            "confirm asks three safety questions on a terminal; no terminal, nothing confirmed"
        )
    answers: dict[str, bool] = {}
    for key, question in SERVER_QUESTIONS:
        print(f"{question} [yes/no]: ", end="", file=sys.stderr, flush=True)
        try:
            reply = input().strip().lower()
        except EOFError:
            reply = ""
        if reply != "yes":
            raise SafetyAckRequired("not confirmed: every safety question needs the answer yes")
        answers[key] = True
    return answers


def _server_jobs_text(jobs: list[dict[str, Any]]) -> str:
    rows = [
        f"{j['id']}\t{j['state']}\t{j['name']}" + (f"\t{j['reason']}" if j.get("reason") else "")
        for j in jobs
    ]
    return "\n".join(rows) or "no jobs"


def _server_run(ctx: AppContext, p: ServerParams) -> Result:
    import logging

    from kerf.server import server as ss

    if not 0 <= p.tcp_port <= 65535:
        raise UsageError("--tcp-port must be between 0 and 65535")
    opts = ss.ServerOptions(
        bind=ss.check_bind(p.bind), tcp_port=None if p.tcp_port == 0 else p.tcp_port
    )
    if not ctx.options.quiet:
        logging.getLogger("kerf.server").setLevel(logging.INFO)
    server = ss.Server(ctx, opts).start()
    ss.run_until_signal(server)
    return Result({"ok": True}, "server stopped")


def _server(ctx: AppContext, p: ServerParams) -> Result:
    import base64

    from kerf.server import client as sc
    from kerf.server.protocol import MAX_LINE

    def arity(n: int) -> list[str]:
        if len(p.args) != n:
            raise UsageError(f"server {p.action} takes {n} argument(s), got {len(p.args)}")
        return p.args

    if p.action == "run":
        arity(0)
        return _server_run(ctx, p)

    def conn() -> sc.ServerClient:
        return sc.connect(ctx, tcp=p.tcp, port=p.tcp_port, token_file=p.token_file)

    if p.action == "status":
        arity(0)
        with conn() as c:
            st = c.call("status")
        m, run = st["machine"], st.get("running")
        lines = [f"machine: {m['state']}" + (f" ({m['status']})" if m.get("status") else "")]
        if run:
            total = run.get("total") or run.get("lines")
            lines.append(f"running: {run['job']} {run['name']} ({run['acked']}/{total} lines)")
        else:
            lines.append("running: nothing")
        lines.append(f"waiting: {st['waiting']} job(s); confirmed: {len(st['confirmed'])}")
        return Result(st, "\n".join(lines), informational=False)
    if p.action == "queue":
        arity(0)
        with conn() as c:
            q = c.call("queue")
        return Result(q, _server_jobs_text(q["jobs"]), informational=False)
    if p.action == "submit":
        (raw,) = arity(1)
        path = Path(raw)
        limit = (MAX_LINE - 64 * 1024) // 4 * 3
        try:
            size = path.stat().st_size
            if size > limit:
                raise KerfError(f"{path.name} is too large to submit ({size} bytes)")
            data = path.read_bytes()
        except OSError as exc:
            raise KerfError(f"cannot read {path.name}: {exc.strerror}") from exc
        options = {k: v for k, v in (("origin", p.origin), ("anchor", p.anchor)) if v}
        with conn() as c:
            res = c.call(
                "submit",
                project_b64=base64.b64encode(data).decode("ascii"),
                name=p.name or path.stem,
                options=options,
            )
        return Result(res, f"queued job {res['job']}", informational=False)
    if p.action == "check":
        (job,) = arity(1)
        with conn() as c:
            res = c.call("check", job=job)
        text = [f"{r['severity'].upper()} {r['code']}: {r['message']}" for r in res["issues"]]
        text += [f"WARN {w['code']}: {w['message']}" for w in res["planner_warnings"]]
        text.append("preflight: ok" if res["ok"] else "preflight: BLOCKED")
        return Result(res, "\n".join(text), 0 if res["ok"] else 3, informational=False)
    if p.action == "cancel":
        (job,) = arity(1)
        with conn() as c:
            res = c.call("cancel", job=job)
        return Result(res, f"job {job}: {res['state']}")
    if p.action == "confirm":
        (job,) = arity(1)
        if p.tcp:
            raise UsageError("confirm works only on the machine's Unix socket (drop --tcp)")
        answers = _ask_safety()
        with conn() as c:
            res = c.call("confirm", job=job, safety=answers)
        if res["state"] == "running":
            return Result(res, f"job {job} started; stay at the machine")
        return Result(res, f"job {job} confirmed; it starts when the running job ends")
    if p.action == "stop":
        arity(0)
        with conn() as c:
            res = c.call("stop")
        return Result(res, "safe stop sent" if res["stopping"] else "nothing was running")
    raise UsageError(f"unknown server action {p.action!r}")


def _gui_only(_ctx: AppContext, _p: Any) -> Result:
    raise KerfError("this command is GUI-only")


class RegistrationParams(Params):
    points: Path


def _registration(_ctx: AppContext, p: RegistrationParams) -> Result:
    _, info = load_registration(p.points)
    return Result(info, f"{info['mode']} fit, rms {info['residual_rms_mm']:.3f} mm")


for _cid, _title, _sc, _fires in (
    ("project.new", "New project", "Ctrl+N", False),
    ("project.open", "Open project", "Ctrl+O", False),
    ("project.save", "Save project", "Ctrl+S", False),
):
    register(_cid, _title, NoParams, _gui_only, shortcut=_sc, fires_laser=_fires)

register("export.gcode", "Export G-code", GcodeParams, _gcode, shortcut="Ctrl+E", cli="gcode")
register("preview", "Preview image", PreviewParams, _preview, shortcut="Alt+P", cli="preview")
register("check", "Check job (preflight)", CheckParams, _check, cli="check")
register("ports", "List ports", PortsParams, _ports, cli="ports")
register("machine.probe", "Probe machine", ProbeParams, _probe, cli="probe")
register("machine.home", "Home", NoParams, _home, shortcut="Ctrl+H", cli="home")
register("machine.unlock", "Unlock", NoParams, _unlock, cli="unlock")
register("machine.virtual", "Connect Virtual A5 (simulator)", NoParams, _gui_only)
register("machine.jog", "Jog", NoParams, _gui_only)
register("job.simulate", "Simulate job (dry run)", SimulateParams, _simulate, cli="simulate")
register("job.frame", "Frame", FrameParams, _frame, shortcut="Ctrl+F", cli="frame",
         fires_laser=True)  # fmt: skip
register("machine.fire", "Fire (hold)", NoParams, _gui_only, fires_laser=True)
register("job.run", "Run job", RunParams, _run, shortcut="Ctrl+Enter", cli="run", fires_laser=True)
register("job.pause", "Pause/resume", NoParams, _gui_only, shortcut="Space")
register("job.stop", "Stop", NoParams, _gui_only, shortcut="Esc")
register("batch.run", "Batch", BatchParams, _batch, cli="batch", fires_laser=True)
register("materials", "Materials", LibraryParams, _materials, shortcut="Ctrl+M", cli="materials")
register("presets", "Presets", LibraryParams, _presets, cli="presets")
register("machines", "Machine profiles", LibraryParams, _machines, cli="machines")
register("testgrid", "Material test grid", GridParams, _testgrid, cli="testgrid")
register("server", "Job server", ServerParams, _server, cli="server", fires_laser=True)
register("rotary.setup", "Rotary setup", NoParams, _gui_only, fires_laser=True)
register("camera.calibrate", "Camera calibrate/align", NoParams, _gui_only, fires_laser=True)
register("registration", "Registration", RegistrationParams, _registration,
         cli="gcode --register")  # fmt: skip
