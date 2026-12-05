# Architecture

!!! info "Status: core library partly implemented (plan §3, §5, §10)"
    Implemented: `kerf.core` (units, geometry, document, project file, config), `kerf.plan` (line, fill, raster, job, rotary, estimate), `kerf.grbl` (protocol, transport, simulator, streamer, controller), `kerf.registration` and `kerf.materials`. `kerf.gcode`, `kerf.importers` and `kerf.app` (with the CLI) too. `kerf.gui` and `kerf.qtbridge` have the window, canvas, tools, panels and camera dock (Tasks 16, 17, 21); `kerf.vision` and `kerf.app.camera_service` are done (Task 21). The Machine dock, console, preview window and start-job wizard are done too (Task 18). The rotary, registration and batch dialogs, test grid, autosave and recovery are done too (Tasks 20, 22, 23). Planned: packaging. See the [Roadmap](roadmap.md). The authority is [plan.md](../specs/001-kerf-laser-app/plan.md); §10 amendments override earlier text.

Kerf is a PySide6 desktop app and a `kerf` CLI over one pure, deterministic planner and emitter. Both front ends reach the same services, so a GUI job and a CLI job produce the same G-code bytes.

## Layers and packages

```mermaid
flowchart TB
    subgraph surfaces[Surfaces]
        gui["kerf.gui (widgets, canvas, panels)"]
        cli["kerf.cli (argparse)"]
    end
    cmds["kerf.app.commands (Command registry)"]
    svc["kerf.app.services: DocumentService, JobService, MachineService, MaterialService, BatchRunner, CameraService"]
    gui --> cmds
    cli --> cmds
    cmds --> svc
    subgraph qtfree[Qt-free packages]
        core["kerf.core: units, geometry, document, project io, config, presets"]
        plan["kerf.plan: shapes to paths, line/fill/raster planners, IR"]
        gcode["kerf.gcode: emit, parse, preflight"]
        grbl["kerf.grbl: protocol, transport, fake, streamer, controller"]
        vision["kerf.vision: lens calibration, homography, overlay, targets"]
        reg["kerf.registration: fits"]
        imp["kerf.importers: svg, dxf, image"]
        mat["kerf.materials: db"]
    end
    svc --> core
    svc --> plan
    svc --> gcode
    svc --> grbl
    svc --> vision
    svc --> reg
    svc --> imp
    svc --> mat
    qb["kerf.qtbridge: font to outline, QImage/ndarray"]
    gui --> qb
```

The plan's §3 diagram shows `kerf.core`, `kerf.plan` (with `kerf.gcode`), `kerf.grbl` and `kerf.vision` (with `kerf.registration` and `kerf.importers`) under `kerf.app.services`. `kerf.materials` appears in §4.6 and Task 14 but not in the §3 diagram; it is drawn here as a sibling package.

| Package | Responsibility | Status |
|---|---|---|
| `kerf.core` | units, geometry, document model, assets, project zip I/O, config/prefs/profiles/presets, atomic writes, `KerfError` hierarchy | done (Tasks 3, 4, 13) |
| `kerf.plan` | shapes to polylines, line/fill/raster planners, IR, `plan_job`, `apply_job_transforms`, rotary scale | done (Tasks 5-8) |
| `kerf.gcode` | `emit_gcode`, `parse_gcode`, `preflight`, headless `render.py` (A17) | done (Task 9) |
| `kerf.grbl` | protocol parser, transports, `FakeGrbl`, `Streamer`, `Controller` | done (Tasks 10-12) |
| `kerf.vision`, `kerf.registration` | camera sources, lens calibration, alignment, overlay; point fits | registration fit done (8b); vision done (21); registration dialog planned (22) |
| `kerf.importers` | SVG, DXF, image import behind safe parsers | done (Task 19) |
| `kerf.materials` | SQLite material/recipe database | done (Task 14) |
| `kerf.app` | services, command registry, batch runner, workflows | done (Task 15) |
| `kerf.gui`, `kerf.qtbridge` | the only packages allowed to import `PySide6` | Tasks 16, 17, 21 done; 18, 20, 22, 23 planned |

## Layering rule

`kerf.core`, `kerf.plan`, `kerf.gcode`, `kerf.grbl`, `kerf.vision`, `kerf.registration`, `kerf.importers` and `kerf.app.services` never import `PySide6`. Only `kerf.gui` and `kerf.qtbridge` may.

This is test-enforced (implemented, Task 1): `tests/unit/test_layering.py` uses `tests/support/layering.py`, which parses every `.py` file under `kerf/` with `ast` and reports `import PySide6...`, `from PySide6... import`, and literal `importlib.import_module("PySide6...")` / `__import__("PySide6...")` calls outside the allowed top-level subpackages (`gui`, `qtbridge`). A file that fails to parse is reported as a violation, so it cannot hide an import. Fixtures under `tests/fixtures/layering/` (`goodpkg`, `badpkg`) prove the guard fires. Matrix ID: SEC-02.

`kerf.qtbridge` exists so Qt-dependent conversions (font to outline, QImage to ndarray) stay out of the core. Text is stored as resolved outlines (research D5), so the planner and CLI never need fonts.

## Threading model

```mermaid
flowchart LR
    ui["UI thread (Qt event loop)"]
    pool["ProcessPoolExecutor (spawn): plan, emit, dither (A14)"]
    io["Controller I/O thread: reader/writer, status poller"]
    cam["Camera thread (frames throttled to 10 fps)"]
    ui -- "submit job spec (pydantic models, paths)" --> pool
    pool -- "lines / JobPlan" --> ui
    ui -- "run_job, stop, jog (thread-safe API)" --> io
    io -- "ControllerEvent via queued Qt signal bridge" --> ui
    cam -- "frames" --> ui
```

- **UI thread** never does serial I/O, file import over 1 MB, planning or emitting (§5.6). It is never stalled more than 50 ms (UI-04, a perf test with an event-loop latency probe). Esc and Stop call `Controller.stop()`, a non-blocking realtime write.
- **Controller I/O thread** (Task 12): a single thread with an inbound command queue. Realtime bytes are written immediately under a write lock (A23: on a separate path that never waits on the line-write lock); the status poller runs on the same thread. Public API is thread-safe; callbacks fire on that thread, which never touches Qt objects.
- **Planning** runs in a `ProcessPoolExecutor` with the spawn context (A14); inputs are pydantic models and paths, so they pickle. §5.6 still mentions a `QThreadPool` worker; A14 replaces it for CPU-bound planning, emitting and dithering.
- **Qt signal bridge** (`kerf.gui.controller_bridge`): `ControllerEvent`s cross to the UI through a queued signal. It coalesces `LineAcked` and `StatusUpdated` to at most 20 Hz (A15). The console widget keeps at most 5 000 lines (ring buffer); the full log goes to a file. UI-04 includes a 1 kHz ack storm.
- **Camera** (Task 21) runs in its own thread; overlay frames are throttled to 10 fps or less. A lost camera emits `CameraLost` and the overlay keeps the last frame (V-05).

## Uniform surfaces

Every capability is registered once in `kerf.app.commands.REGISTRY` (`Command(id, title, params, handler, shortcut, cli, fires_laser)`). GUI menus, shortcuts and CLI subcommands bind to it. `test_surface_parity.py` asserts every command marked GUI and CLI has both bindings. CLI commands that fire the laser require `--confirm-safety` and exit 2 without it. See plan §4.7 for the capability table.

## See also

[Job pipeline](job-pipeline.md), [Safety model](safety-model.md), [Testing](testing.md), [Roadmap](roadmap.md).
