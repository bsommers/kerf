# Research & decisions — Spec 001

## D1. Stack: Python 3.12 + PySide6 (decided by owner, 2026-12-03)

| Need | Choice | Why / alternatives rejected |
|---|---|---|
| GUI + canvas | PySide6 (`QGraphicsScene`, `QUndoStack`) | Mature 2D scene graph and LGPL licence. Tauri/Electron would need a canvas and undo system written from scratch |
| Serial | `pyserial` | De-facto standard; works on all 3 OSes; `serial.tools.list_ports` for auto-detect |
| Camera | `opencv-python-headless` + `numpy` | Calibration and homography functions; headless build avoids clashing with Qt's own plugins |
| Schemas | `pydantic` v2 | Validated, versioned file and config models |
| SVG | `svgelements` | Pure-Python; parses transforms, arcs and units. Run it behind `defusedxml` (see T-SEC) |
| DXF | `ezdxf` | Pure-Python, maintained |
| Offsets (kerf) | `pyclipper` | Robust polygon offsetting and boolean operations |
| Raster | `numpy` + `Pillow` | Dithering and resampling; Pillow's decompression-bomb guard |
| Paths | `platformdirs` | Per-OS config and data directories |
| Batch file | `tomllib` (stdlib) read / `tomli-w` write | Readable by humans |
| Tests | `pytest`, `pytest-qt`, `hypothesis` | Property tests for geometry and the protocol |
| Lint/type | `ruff`, `mypy --strict` (core packages) | |
| Package | PyInstaller, one build per OS in CI | |

No network access at runtime: no telemetry and no update check.

## D2. Internal units are millimetres, always

Every model, IR and G-code value is in mm. G-code always emits `G21` and never `G20`. Inches exist only at
the display and input boundary (`kerf.core.units`). This removes a whole class of mixed-unit bugs.

## D3. Laser power uses `M4` (dynamic) by default

In GRBL laser mode (`$32=1`), `M4` scales power with actual speed and gives **zero power when motion stops**.
A stalled stream, feed hold or USB drop therefore never leaves a stationary beam burning. `M3` (constant)
is available per layer only as an explicit opt-in, with spindle-stop on hold (plan A6). Every program ends with `M5 S0`.

## D4. Preview is drawn from the emitted G-code

The preview parses `emit_gcode(plan)` back into moves (`parse_gcode`). Preview and output can therefore never
disagree. The round-trip IR → G-code → moves is an invariant test (E-05).

## D5. Text is stored as resolved outlines

`TextShape` stores the font request **and** the resolved outline path, captured when the text is edited (Qt runs only in the GUI).
The planner reads only the outline. Results: the core stays Qt-free, the CLI needs no fonts, and a project
produces byte-identical G-code on every OS, even when a font is missing there.

## D6. Rotary (roller) maths — independent of object diameter

The R3 replaces the Y motor. GRBL converts commanded Y (mm) to steps using `$101` (steps/mm of the belt).
On a roller rotary, the object's surface moves exactly as far as the roller surface does, provided it does not slip:

```
surface_mm_per_step = π · D_roller / steps_per_rev
commanded_Y        = surface_Y · steps_per_rev / (π · D_roller · $101)   ⇒   y_scale = steps_per_rev / (π · D_roller · $101)
```

The object diameter affects only the circumference limit (`π · D_object`) and the preview wrap. Calibration
burns a commanded 100 mm line and the user enters the measured length: `y_scale ← y_scale · 100 / measured`.
**We scale Y (and F per move, plan A10) while emitting G-code; we never rewrite `$101`.** That avoids EEPROM writes and the risk of
forgetting to restore the value.

## D7. Registration = least-squares fit applied as a job transform

Fits: 1 point → translate; 2 points → rigid (rotation and translation); 3 or more → similarity (Umeyama) or rigid. The
result is stored on the document as `job.registration: Affine`, so shapes are never mutated. The planner applies it, and so,
through D4, does the preview.

## D8. Camera = lens calibration + per-setup homography

The lens uses a chessboard (`cv2.calibrateCamera`) and is calibrated once per camera. Alignment is a homography
from undistorted image pixels to bed mm, solved from ≥4 burned target crosses (`cv2.findHomography`, RANSAC),
and stored **for each setup profile** (`flat`, `honeycomb` +22 mm, `rotary` on columns). Material height changes the
projection, so one homography cannot serve every setup.

## D9. Streaming = GRBL character counting

The streamer tracks how many bytes have been sent but not yet acknowledged, and keeps that count ≤ `rx_buffer_size` (default 127 of 128, configurable,
because some 32-bit boards have larger buffers). Realtime bytes (`?`, `!`, `~`, `0x18`, `0x85`, overrides) bypass the count.
Ping-pong mode stays available as a fallback setting.

## Hardware unknowns — must be measured (Task 2 probe + HIL checklist)

These are **not assumed**. The A5 profile ships with the defaults below, each marked `unverified` until it is probed.

| Unknown | Shipped default | How we find out |
|---|---|---|
| Firmware/version | — | `$I`, welcome banner |
| S max (`$30`) | 1000 | `$$` |
| Laser mode (`$32`) | must be 1 | `$$`; preflight blocks if 0 |
| Homing switches (`$22`) | assumed **absent** | `$$`; the A5 is commonly sold without limit switches |
| Max rates/accel (`$110–$121`) | read at connect | `$$` |
| Steps/mm (`$100/$101`) | read at connect | `$$` (needed for rotary) |
| RX buffer size | 128 | `$I` options field `[OPT:...,blocks,rxbytes]` where present |
| Origin corner | front-left | HIL: jog +X/+Y and watch the head |
| R3 steps/rev, roller Ø | 3200 steps/rev, 20 mm (placeholders) | R3 documentation + calibration wizard |
| Air assist control | `manual` (prompt the operator) | Check whether the pump is wired to the controller's air header; if so, `M8` |
| Does USB disconnect reset the board? | assume yes (position lost) | HIL |
| Pointer/fire behaviour at low S | `G1 F1000` + `M3 S<n>`, then `M5 S0` | HIL with the beam pointed at scrap |

## Safety note

Diode lasers like the A5 emit at roughly 445–455 nm. The app's safety acknowledgement reminds the operator to wear eye
protection **rated (OD) for the laser's wavelength**. The app does not certify any eyewear.

## D10. Future Rust UI: Iced (decided by owner, 2026-12-03)

When the UI moves from PySide6 to Rust, it uses **[Iced](https://iced.rs)** (Elm-style, pure-Rust, cross-platform, GPU-rendered
canvas widget). Consequences for the Python phase:

- Keep every non-UI concern Qt-free and behind the plan §4 contracts (already enforced by the layering test), so the
  planner, G-code, GRBL and vision layers can be ported or wrapped (e.g. via PyO3) without touching UI code.
- The GUI talks to the core only through `kerf.app.commands` / services; no business logic in `kerf.gui`. That is the
  seam an Iced front end replaces.
- Persisted formats (project zip, profiles, material DB, batch files) are language-neutral (JSON, SQLite, TOML) and
  versioned, so a Rust build reads the same files.
- No Qt-specific data (QPainterPath, QImage) is ever persisted; text is stored as outlines (D5).
