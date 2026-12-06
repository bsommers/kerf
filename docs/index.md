# Kerf

Kerf is a desktop application and command-line tool for designing and running jobs on **GRBL-controlled diode lasers**.
It is independent software in the same category as LightBurn. It is tuned first for the **ATOMSTACK A5** and its accessories:
the R3 roller rotary, air assist and honeycomb table.

!!! warning "Early development"
    Kerf is not ready for laser work yet: nothing has been tested on a real machine. Implemented today: the project scaffold and verification gate, the units and
    geometry core, the document model and project file format, the GRBL message parser, serial transport and simulator, the line, fill, image and job planners with rotary scaling, the GRBL streamer and controller, registration fitting, machine profiles and presets, the material database, the G-code emitter with preflight and preview, SVG/DXF/image import, the `kerf` command line with batch runs, the headless job server (`kerf server`), the desktop app (`kerf-gui`: bed and fixture canvas in mm or inches, drawing and text tools, layers, properties, material picker, undo/redo) camera calibration, alignment and overlay, the registration dialog, rotary (R3) setup with a calibration wizard, the Batch window, test grid and interval test, autosave with crash recovery, and machine control (Machine dock, console, preview with playback, start-job wizard, the Virtual A5 dry-run window; simulator-tested only). Everything else in these docs is the **design**, and each page shows its status
    at the top. See the [Roadmap](system/roadmap.md) for progress.

## Planned capabilities

| Area | What Kerf will do |
|---|---|
| Canvas | True-scale bed view, mm or inch display, primitives, text, SVG/DXF/image import, undo/redo |
| Operations | Line (cut/score), fill (scanline engrave) and image (raster, dithering) layers with passes and air assist |
| Machine | Connect over USB serial, jog, home/unlock, set origin, frame, low-power pointer, run/pause/stop |
| Alignment | Camera overlay with lens calibration and per-setup bed alignment; point-based registration |
| Rotary | R3 roller rotary with a calibration wizard |
| Library | Machine profiles, layer presets, a material database |
| Batch | Queued jobs with operator prompts; resumable at copy boundaries; same runner in GUI and CLI |

## Where to start

- **Using Kerf:** [Installation](user/installation.md) → [Getting started](user/getting-started.md) → [Safety](user/safety.md)
- **Working on Kerf:** [Architecture](system/architecture.md) → [Testing](system/testing.md) → [Contributing](system/contributing.md)
- **The design itself:** [Spec 001](specs/001-kerf-laser-app/spec.md) and its [implementation plan](specs/001-kerf-laser-app/plan.md)

!!! danger "Laser safety"
    Class 4 diode lasers can blind you and start fires. Wear eyewear rated (OD) for your laser's wavelength (about 450 nm for
    the A5), and never leave a running job unattended. Software cannot make an unattended laser safe.

---

Kerf is free software, licensed under the [GNU GPL v3.0 or later](https://github.com/bsommers/kerf/blob/main/LICENSE).
