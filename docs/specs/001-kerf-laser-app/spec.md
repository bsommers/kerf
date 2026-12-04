# Spec 001 — Kerf: a GRBL laser engraving & cutting application

> Working name **Kerf** (package `kerf`). Rename freely before Task 1 lands; nothing else depends on it.

## What

A cross-platform (Linux, Windows, macOS) desktop application, plus a headless CLI, for designing and running
jobs on GRBL-controlled diode lasers. It is in the same category as LightBurn but is an independent
implementation, tuned first for the owner's hardware:

| Item | Relevance to the software |
|---|---|
| ATOMSTACK A5 (marketed "40W", **5.5 W optical**, fixed focus, 400×410 mm) | Default machine profile; GRBL 1.1 over USB serial |
| ATOMSTACK R3 roller rotary (Y-axis, 4 heightening columns) | Rotary mode: Y-scale transform, homing off, circumference wrap |
| ATOMSTACK air assist pump (10–30 L/min) | Per-layer air flag; control is manual or M8/M9, depending on wiring |
| ATOMSTACK honeycomb table 380×284×22 mm | Fixture: usable area overlay + 22 mm height (refocus, camera setup profile) |
| IPL 200–2000 nm safety glasses | Session safety acknowledgement before any laser fire. Check their OD rating **at ~450 nm** before relying on them; the app does not certify eyewear |

## Why

The owner wants one tool that covers the full workflow: draw or import, assign cut, fill or image settings
from a material database, align to the material with a camera or registration points, then run single jobs or
batches. It must handle flat-bed and rotary setups.

## User-facing capabilities (acceptance level)

1. **Canvas & primitives.** Bed view at true size, a grid shown in mm or inches, pan and zoom. Rectangle (with corner
   radius), ellipse, polygon or star, line or polyline, Bézier path, and text (converted to outline). Select, move,
   scale, rotate, mirror, align, distribute, group, undo and redo.
2. **Layers / operations.** Colour-keyed layers with mode `line` (cut/score), `fill` (scanline engrave) or
   `image` (raster). Each has speed, power min/max, passes, air assist, interval, angle, overscan, dither and kerf.
3. **Import.** SVG, DXF, PNG/JPG/BMP. **Export** G-code (`.nc`) and a preview PNG.
4. **Machine configuration.** Bed size in mm **or inches**, origin corner, S-max, baud, homing present or absent,
   accessories. A bundled ATOMSTACK A5 profile. Multiple profiles can be saved.
5. **Machine control.** Connect or disconnect, auto-detect the port, console, home (`$H`), unlock (`$X`), jog with step sizes in
   display units, set the work origin, go to a position, **frame** the job (laser off or low power), low-power
   **fire** for pointing, and run, pause, resume or stop with progress and estimated time remaining.
6. **Job origin modes.** Absolute coordinates, user origin, or current position, with a 9-point anchor.
7. **Presets.** Named layer-setting presets and machine profiles, kept between sessions.
8. **Material database.** Materials × thickness × operation → recipe for a laser module. Seeded starting
   points are marked *unverified*. Search, apply to a layer, save the current layer as a recipe, and import or export.
9. **Rotary (R3).** Enable per document, set roller parameters, run a calibration wizard, wrap the preview, and run
   preflight checks: homing disabled, design height ≤ object circumference.
10. **Camera.** Choose a USB camera, calibrate lens distortion, align the camera to the bed (burn targets, then click
    or detect them), show a live or captured overlay under the design, and keep separate alignment profiles for each
    setup (flat, honeycomb, rotary).
11. **Registration.** Capture 2 or more reference points on the workpiece, by jogging to them or clicking them in the camera view, and map
    the design onto them (translate, rigid or similarity). The fit residual is reported.
12. **Batch.** A queue of jobs (project, copies, origin mode, and an operator prompt between jobs) that runs in the GUI
    and from the CLI. Progress is saved after each copy so the batch can resume at a copy boundary (never mid-burn).
13. **Common workflows.** Start-job wizard (safety → focus → air → frame → run), material test grid
    (power × speed), line-interval test, rotary setup, camera setup, and cut-out-of-engraving
    (engrave, then cut).
14. **Files.** Save and open projects (`.kerf`), recent files, autosave and crash recovery.

## Out of scope (v1)

Z-axis or autofocus (the A5 is fixed-focus). Chuck-type rotaries. Wi-Fi or network controllers. Nesting.
Print-and-cut with an external printer. Cloud sync. Plugins. Galvo lasers. Writing GRBL `$` settings
automatically (only by explicit user action, after a backup).
