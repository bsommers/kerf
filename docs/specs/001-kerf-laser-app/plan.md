# Implementation Plan — Spec 001: Kerf GRBL laser app

Companion docs: [spec.md](spec.md) (what/why) · [research.md](research.md) (decisions D1–D9, hardware unknowns) ·
[data-model.md](data-model.md) (persisted schemas) · [quickstart.md](quickstart.md) (how to see it work).

> **Review status:** adversarially reviewed 2026-12-03. **§10 Amendments are binding and override any conflicting text above them.**

## 1. Goal

Ship `kerf`, a PySide6 desktop app and a `kerf` CLI that runs on Linux, Windows and macOS. With it, an ATOMSTACK A5 owner can design or import
artwork on a true-scale canvas, assign settings from presets or a material database, align to the work using a camera or
registration points, and run single jobs or resumable batches on flat-bed or R3 rotary setups. Every G-code byte comes from
one pure, deterministic planner and emitter, and both the GUI and the CLI use it.

## 2. Motivation (measured)

- This is a new project, so there is no prior failure data. The owner's hardware (A5 + R3 + air assist + honeycomb) is the driver.
- Measurable targets this plan commits to are listed below. They are checked by the `perf` and `hil` tiers:
  - Emit G-code for a 100k-segment vector job in **< 2 s**. Emit a 200×200 mm @ 254 DPI image job in **< 15 s** with **< 400 MB** peak RSS (re-baselined by measurement, see A12).
  - UI thread is never blocked for **> 50 ms** while streaming (watchdog test).
  - The streamer keeps the GRBL RX buffer full: during a long run on the fake GRBL, the planner queue never starves for more than 1 status interval.
  - Registration residual is reported. Camera alignment target: **≤ 1.0 mm** residual over the bed (HIL).
  - Rotary calibration: commanded 100 mm on a can → measured within **±0.5 mm** after one calibration pass (HIL).

## 3. Architecture

```
                 ┌──────────────── kerf.gui (PySide6 widgets, canvas, panels) ───────────────┐
                 │                                                                            │
 keyboard/mouse ─┤   kerf.app.commands  (Command registry: one entry per capability)          ├─ kerf.cli (argparse)
                 │          │                                                                 │
                 └──────────┼─────────────────────────────────────────────────────────────────┘
                            ▼
 kerf.app.services ── DocumentService · JobService · MachineService · MaterialService · BatchRunner · CameraService
        │                  │                 │                          │
        ▼                  ▼                 ▼                          ▼
 kerf.core            kerf.plan           kerf.grbl                 kerf.vision
 units, geometry,     shapes→paths,       protocol parser,          lens calib, homography,
 document, project    line/fill/raster    transport, fake_grbl,     overlay warp, target detect
 io, config,          planners, IR,       streamer, controller      kerf.registration (fits)
 presets, materials   kerf.gcode emit/    (thread)                  kerf.importers (svg/dxf/img)
                      parse, preflight
```

**Layering rule (enforced by test `tests/unit/test_layering.py`).** `kerf.core`, `kerf.plan`, `kerf.gcode`, `kerf.grbl`, `kerf.vision`,
`kerf.registration`, `kerf.importers` and `kerf.app.services` never import `PySide6`. Only `kerf.gui` and `kerf.qtbridge` may. `kerf.qtbridge` holds font→outline conversion and the
QImage↔ndarray converters.

**Data flow of a job.**
`Document` → `plan_job()` → `JobPlan` (toolpath IR, mm, power 0..1) → `apply_job_transforms()` (origin, registration, rotary y_scale)
→ `emit_gcode()` (iterator of lines) → `preflight()` → `Streamer` → `Controller` → serial.
The preview is `parse_gcode(emit_gcode(...))` (D4).

## 4. Contracts

Pydantic models for persisted data are in [data-model.md](data-model.md). Runtime seams are below. **These signatures are frozen by
Task 3–12 tests; changing one means changing the plan first.**

### 4.1 Units & geometry — `kerf/core/units.py`, `kerf/core/geometry.py`

```python
class Unit(StrEnum): MM = "mm"; IN = "in"
MM_PER_IN: Final = 25.4
def to_mm(v: float, u: Unit) -> float
def from_mm(mm: float, u: Unit) -> float
def parse_length(text: str, default: Unit) -> float          # "10" "1.5in" "3/8 in" "25.4 mm" "1'" ✗ → mm; raises UnitParseError
def format_length(mm: float, u: Unit, decimals: int | None = None) -> str   # mm: 2dp, in: 3dp default

@dataclass(frozen=True, slots=True) class Pt: x: float; y: float
@dataclass(frozen=True, slots=True) class Rect: x0: float; y0: float; x1: float; y1: float   # x0<=x1, y0<=y1
Affine = tuple[float, float, float, float, float, float]
IDENTITY: Final[Affine]
def compose(a: Affine, b: Affine) -> Affine                    # apply b then a
def invert(a: Affine) -> Affine                                # raises SingularTransformError
def apply(a: Affine, p: Pt) -> Pt
@dataclass(frozen=True) class Polyline: pts: tuple[Pt, ...]; closed: bool
def flatten_path(d: str, tol_mm: float = 0.01) -> list[Polyline]   # SVG path data incl. arcs/béziers; raises PathSyntaxError
def bounds(polys: Iterable[Polyline]) -> Rect | None
```

### 4.2 Toolpath IR & planners — `kerf/plan/ir.py`, `kerf/plan/{shapes,line,fill,raster,job}.py`

```python
@dataclass(frozen=True, slots=True)
class Move:
    x: float; y: float          # mm, machine frame after transforms
    power: float                # 0.0..1.0 fraction of S-max; 0 for rapids
    feed: float | None          # mm/min; None = rapid (G0)

@dataclass(frozen=True)
class Toolpath:
    layer_id: str; mode: Literal["line","fill","image"]; laser_on: Literal["M4","M3"]; air: bool
    moves: Sequence[Move]       # may be a lazy sequence for raster (bounded memory)

@dataclass(frozen=True)
class PlanWarning: code: str; message: str; shape_id: UUID | None   # codes: OPEN_PATH_FILL, EMPTY_LAYER, TINY_SEGMENT, OVER_CIRCUMFERENCE …

@dataclass(frozen=True)
class JobPlan:
    toolpaths: tuple[Toolpath, ...]   # passes already expanded, output order resolved
    bounds: Rect | None              # burn bounds (power>0 moves) incl. overscan for travel bounds separately
    travel_bounds: Rect | None
    est_seconds: float               # trapezoidal estimate using machine accel if known else constant-feed
    warnings: tuple[PlanWarning, ...]

def shape_to_polylines(s: Shape, tol_mm: float = 0.01) -> list[Polyline]        # applies shape.transform
def plan_line(polys: list[Polyline], st: CutSettings, inner_first: bool, optimize: bool) -> list[Move]
def plan_fill(polys: list[Polyline], st: CutSettings) -> list[Move]          # even-odd scanlines, angle, bidir, overscan
def plan_raster(img: np.ndarray, placement: Affine, w_mm: float, h_mm: float, st: CutSettings) -> Iterator[Move]
def plan_job(doc: Document, assets: AssetStore, machine: MachineProfile) -> JobPlan   # PURE; no I/O except AssetStore.read

@dataclass(frozen=True)
class JobContext:                       # runtime facts the transform needs
    origin_mode: Literal["absolute","user_origin","current_position"]
    current_wpos: Pt | None             # required for current_position
    rotary: RotarySettings | None
def apply_job_transforms(plan: JobPlan, doc: Document, ctx: JobContext) -> JobPlan  # anchor, registration, rotary y_scale
```

### 4.3 G-code — `kerf/gcode/emit.py`, `kerf/gcode/parse.py`, `kerf/gcode/preflight.py`

```python
@dataclass(frozen=True)
class EmitOptions: s_max: int; air: Literal["manual","M7","M8"]; decimals: int = 3; header_comment: bool = True

def emit_gcode(plan: JobPlan, opt: EmitOptions) -> Iterator[str]
    # Contract: first non-comment lines: "G21", "G90", "M5 S0";  each toolpath: air on/off per opt, "M4"/"M3",
    # G0 for power==0 travel, G1 with F only when changed and S only when changed; S = round(power*s_max);
    # last lines: "M5 S0", air off (if not manual), "G0 X.. Y.." only if requested (no auto-return in v1).
    # Never emits: G20, G28, G30, $-commands, M3/M4 without S, any Z word, any line > 70 chars.
    # Deterministic: same (plan, opt) → byte-identical output.

def parse_gcode(lines: Iterable[str]) -> Iterator[Move]   # subset: G0 G1 G21 G90 G91 M3 M4 M5 S F X Y, comments; raises GcodeParseError(line_no)

@dataclass(frozen=True)
class PreflightIssue: code: str; severity: Literal["block","warn"]; message: str
def preflight(plan: JobPlan, doc: Document, ctx: JobContext, machine: MachineProfile, fixture: Fixture | None,
              live: LiveMachineFacts) -> list[PreflightIssue]   # sole owner of every issue code (see A2)
    # block: OUT_OF_BED, LASER_MODE_OFF ($32!=1), S_MAX_MISMATCH ($30 != profile.s_max), ALARM_STATE, NOT_IDLE,
    #        ROTARY_HOMING_ENABLED, NO_SAFETY_ACK, CURRENT_POS_UNKNOWN (current_position mode)
    # warn:  OVER_CIRCUMFERENCE, FIXTURE_OUTSIDE (job outside honeycomb), UNVERIFIED_RECIPE, AIR_MANUAL_REMINDER
@dataclass(frozen=True)
class LiveMachineFacts: settings: Mapping[int, str]; state: MachineState; wpos: Pt | None; safety_ack: bool
```

### 4.4 GRBL — `kerf/grbl/{protocol,transport,fake,streamer,controller}.py`

```python
class MachineState(StrEnum): IDLE RUN HOLD JOG ALARM DOOR CHECK HOME SLEEP UNKNOWN
@dataclass(frozen=True) class StatusReport: state: MachineState; substate: int | None; mpos: Pt | None; wpos: Pt | None;
                                            wco: Pt | None; feed: float | None; spindle: float | None;
                                            planner_free: int | None; rx_free: int | None; ov: tuple[int,int,int] | None; pins: str
GrblMsg = Ok | Error(code:int) | Alarm(code:int) | Status(StatusReport) | Welcome(version:str) | Setting(n:int, value:str)
        | Feedback(text:str) | Bracket(kind:str, body:str) | Unknown(raw:str)
def parse_line(line: str) -> GrblMsg          # NEVER raises; tolerant of CR, whitespace, MPos- or WPos-only reports
ERROR_TEXT: Mapping[int, str]; ALARM_TEXT: Mapping[int, str]   # GRBL 1.1 tables

class RT(bytes, Enum): STATUS=b"?" HOLD=b"!" RESUME=b"~" RESET=b"\x18" JOG_CANCEL=b"\x85"
                       FEED_100=b"\x90" FEED_P10=b"\x91" FEED_M10=b"\x92" SPINDLE_100=b"\x99" SPINDLE_P10=b"\x9a" SPINDLE_M10=b"\x9b"

class Transport(Protocol):
    def open(self) -> None; def close(self) -> None; def write(self, data: bytes) -> None
    def readline(self, timeout_s: float) -> str | None        # None on timeout; raises TransportClosed on disconnect
    @property def is_open(self) -> bool
class SerialTransport(Transport): __init__(port: str, baud: int)
class FakeGrbl(Transport): __init__(settings: dict[int,str] | None = None, rx_buffer: int = 128, *, faults: FakeFaults = FakeFaults())
    # simulates: welcome on open/reset, ok/error per line, $$, $I, $G, $H (alarm if $22=0 → error:5), $X, $J=, ?, !, ~, ^X,
    # rx-buffer overflow detection (asserts), motion time at feed (scaled by time_scale), alarms on soft-limit
@dataclass class FakeFaults: drop_after_lines: int | None; error_on_line: int | None; alarm_after_s: float | None;
                             garble_rate: float = 0; stall_s: float = 0
def list_ports() -> list[PortInfo]               # PortInfo(device, description, vid, pid); CH340/CP210x ranked first

class Streamer:                                  # pure-ish: no threads; driven by Controller
    def __init__(self, rx_buffer: int, mode: Literal["char_count","ping_pong"])
    def can_send(self, line: str) -> bool
    def on_sent(self, line: str) -> None
    def on_ack(self, msg: Ok | Error) -> str     # returns the acked line; raises StreamerDesync if no line pending
    @property def in_flight(self) -> int

class ControllerState(StrEnum): DISCONNECTED CONNECTING READY RUNNING PAUSED ALARM ERROR
class Controller:                                 # owns one reader/writer thread; thread-safe public API; callbacks fire on that thread
    def __init__(self, transport_factory: Callable[[], Transport], on_event: Callable[[ControllerEvent], None],
                 status_hz: float = 5.0, clock: Callable[[], float] = time.monotonic)
    def connect(self) -> None; def disconnect(self) -> None          # disconnect: if RUNNING → safe-stop sequence (A5) first
    def send_command(self, line: str) -> Future[GrblMsg]             # console; raises BusyError while RUNNING/PAUSED (C-10)
    def home(self) -> Future[None]; def unlock(self) -> Future[None]
    def jog(self, dx: float, dy: float, feed: float) -> None         # "$J=G91 G21 X.. Y.. F.."; ignored unless READY
    def jog_cancel(self) -> None
    def set_work_origin(self) -> Future[None]                        # "G10 L20 P1 X0 Y0"
    def go_to(self, x: float, y: float, feed: float) -> Future[None]  # via "$J=G90 G21 …" (cancellable)
    def fire(self, power_pct: float, duration_s: float) -> None       # clamped to profile caps; auto-off timer; M5 S0 on any exit
    def frame(self, rect: Rect, power_pct: float, feed: float) -> Future[None]
    def run_job(self, lines: Iterable[str], total: int | None) -> JobHandle
    def pause(self) -> None; def resume(self) -> None
    def stop(self) -> None                                             # safe-stop sequence A5; never blocks the caller
    @property def state(self) -> ControllerState; @property def last_status(self) -> StatusReport | None
    def settings(self) -> Mapping[int, str]                           # cached from $$ at connect; refresh_settings() re-reads
ControllerEvent = StateChanged | StatusUpdated | LineAcked(index) | GrblErrorEvent(line_index, code, text)
                | AlarmEvent(code, text) | JobFinished(ok: bool, reason: str) | ConsoleLine(direction, text) | Disconnected(reason)
class JobHandle: def progress(self) -> tuple[int, int | None]; def wait(self, timeout: float | None) -> bool; def cancel(self) -> None
```

**Job error policy.** On `error:N` during a job: **stop** (hold + reset), emit `JobFinished(ok=False)`. Errors are never skipped.

### 4.5 Rotary, registration, vision

```python
# kerf/plan/rotary.py
def initial_y_scale(steps_per_rev: float, roller_d_mm: float, y_steps_per_mm: float) -> float   # D6
def calibrated_y_scale(current: float, commanded_mm: float, measured_mm: float) -> float        # raises ValueError if measured<=0 or ratio outside [0.5, 2]
def rotary_test_doc(length_mm: float = 100) -> Document

# kerf/registration/fit.py
FitMode = Literal["translate","rigid","similarity"]
@dataclass(frozen=True) class Fit: transform: Affine; residual_rms_mm: float; max_err_mm: float; mode: FitMode
def fit_points(design: Sequence[Pt], machine: Sequence[Pt], mode: FitMode | None = None) -> Fit
    # None → auto: 1→translate, 2→rigid, ≥3→rigid (similarity only if requested). Raises RegistrationError on
    # len mismatch, <1 pts, duplicate/collinear-degenerate points, scale outside [0.9, 1.1] for similarity.

# kerf/vision/{source,lens,align,overlay,targets}.py
class CameraSource(Protocol): def open(self) -> None; def read(self) -> np.ndarray | None; def close(self) -> None
class OpenCVCamera(CameraSource): __init__(index: int, width: int | None, height: int | None)
class FileCamera(CameraSource): __init__(paths: Sequence[Path])     # tests + offline
def calibrate_lens(frames: Sequence[np.ndarray], board: tuple[int,int] = (9,6), square_mm: float = 25) -> LensCalibration
    # raises CalibrationError if <10 usable frames or rms_px > 1.0
def solve_alignment(img_pts: Sequence[Pt], bed_pts: Sequence[Pt], lens: LensCalibration | None, setup: str) -> BedAlignment
    # ≥4 pairs; RANSAC; raises CalibrationError if residual_mm > 2.0 (warn > 1.0)
def alignment_targets(machine: MachineProfile, margin_mm: float = 30) -> Document   # 4–9 crosses at known coords
def detect_crosses(frame: np.ndarray, expected: int) -> list[Pt]     # best-effort; GUI falls back to clicks
def warp_to_bed(frame: np.ndarray, lens: LensCalibration | None, align: BedAlignment, px_per_mm: float, bed: Rect) -> np.ndarray
```

### 4.6 Persistence & services

```python
# kerf/core/project.py
def save_project(doc: Document, assets: AssetStore, path: Path) -> None      # atomic
def load_project(path: Path) -> tuple[Document, AssetStore]                    # raises ProjectLoadError / SchemaVersionError
class AssetStore: def put(self, data: bytes) -> str (sha256); def read(self, sha: str) -> np.ndarray (gray uint8); def bytes(self, sha) -> bytes

# kerf/core/config.py   — prefs, machine profiles, presets (load/save/list, atomic, migrate)
# kerf/materials/db.py
class MaterialDB:
    def __init__(self, path: Path)                  # creates + migrates + seeds if empty
    def search(self, text: str = "", category: str | None = None, laser_profile: str | None = None) -> list[MaterialRow]
    def recipes(self, material_id: int, laser_profile: str) -> list[RecipeRow]
    def upsert_recipe(self, material_id: int, laser_profile: str, op: str, st: CutSettings, verified: bool, notes: str) -> int
    def add_material(...) -> int; def delete_material(id) -> None
    def export_json(self, path: Path) -> None; def import_json(self, path: Path, overwrite: bool = False) -> ImportReport

# kerf/app/batch.py
class BatchRunner:
    def __init__(self, batch_path: Path, job_service: JobService, prompt: Callable[[str], bool])  # prompt returns False = abort
    def run(self, resume: bool = False) -> BatchReport   # sequential; persists state after each copy
```

### 4.7 Uniform surfaces — Command registry `kerf/app/commands.py`

```python
@dataclass(frozen=True)
class Command: id: str; title: str; params: type[BaseModel]; handler: Callable[[AppContext, BaseModel], Result];
               shortcut: str | None; cli: str | None; fires_laser: bool
REGISTRY: dict[str, Command]
```

Every capability is registered once. The GUI menus, toolbar, shortcuts and CLI subcommands are generated from or bound to the registry.
A test (`test_surface_parity.py`) asserts that every command marked `surface ⊇ {gui, cli}` in the table below has both bindings.

| Capability | GUI (menu/panel) | Keyboard | CLI | Fires laser |
|---|---|---|---|---|
| New/open/save project | File menu | Ctrl+N/O/S | — (files are the CLI's input) | no |
| Export G-code | File ▸ Export | Ctrl+E | `kerf gcode P.kerf -o out.nc [--origin …]` | no |
| Preview image | Preview window | Alt+P | `kerf preview P.kerf -o out.png` | no |
| Validate/preflight (offline) | Job ▸ Check | — | `kerf check P.kerf [--machine id]` | no |
| List ports | Connection panel | — | `kerf ports` | no |
| Machine info / `$$` backup | Machine ▸ Info | — | `kerf machine probe --port P -o file.json` | no |
| Home / unlock | Control panel | Ctrl+H / — | `kerf machine home|unlock --port P` | no |
| Jog | Jog pad | Arrows (+Shift ×10, +Alt ×0.1), PgUp/PgDn step | — (GUI only by design) | no |
| Frame | Control panel | Ctrl+F | `kerf frame P.kerf --port P --confirm-safety` | if frame_power>0 |
| Fire (pointer) | Control panel (hold-to-fire) | — | — (GUI only by design) | yes |
| Run job | Start button | Ctrl+Enter (opens wizard) | `kerf run P.kerf --port P --confirm-safety [--origin …]` | yes |
| Pause/resume/stop | Control panel | Space / Esc | Ctrl+C in `run` = stop | — |
| Batch | Batch window | — | `kerf batch B.kerfbatch.toml --confirm-safety [--resume]` | yes |
| Materials | Material library dialog | Ctrl+M | `kerf materials list|show|export|import` | no |
| Presets | Layer panel ▸ Presets | — | `kerf presets list|export|import` | no |
| Machine profiles | Settings ▸ Machines | — | `kerf machine list|show|export|import` | no |
| Test grid | Tools ▸ Material test | — | `kerf testgrid --powers 10:100:10 --speeds … -o grid.kerf` | no (generates) |
| Rotary calibration | Tools ▸ Rotary setup | — | — (interactive, GUI only) | yes |
| Camera calibrate/align | Tools ▸ Camera | — | — (interactive, GUI only) | yes (targets) |
| Registration | Tools ▸ Registration | — | `kerf gcode … --register points.json` | no |

CLI commands that fire the laser **require `--confirm-safety`**; without it they exit 2 with a message.

## 5. Global constraints

1. **Units.** Everything internal is mm; G-code is always `G21 G90`; inches exist only in `units.py`, UI widgets and CLI arg parsing.
2. **Purity & determinism.** `plan_job`, `apply_job_transforms`, `emit_gcode` and `parse_gcode` are pure. The same inputs give byte-identical G-code
   on all 3 OSes (golden files in `tests/golden/`, compared in CI on every OS). No dict-order, set-order, locale (`.` decimal always)
   or float-repr dependence: numbers are formatted with `f"{v:.{n}f}"` and `-0.000` is normalized to `0.000`.
3. **Preview = output** (D4). No code draws the preview from anything except `parse_gcode(emit_gcode(...))`.
4. **Laser safety invariants.**
   a. Programs start with `M5 S0` and end with `M5 S0`; default power mode is `M4` (D3).
   b. No laser-firing command is sent unless `preflight()` returns no `block` issues and the session safety ack is set.
   c. `stop()`, `disconnect()`, app exit, an unhandled exception in the controller thread, and the fire timer expiring all lead to laser off (`M5 S0` when
      idle-capable; otherwise `!` + `0x18`).
   d. `fire()` is clamped to `fire_max_pct` and `fire_max_s`; in the GUI it is hold-to-fire.
   e. GRBL `$n=` writes happen only through `MachineService.write_setting()`, after the user confirms and after a `$$` backup file is written.
5. **Layering.** No `PySide6` import outside `kerf.gui` and `kerf.qtbridge` (test enforced). The serial I/O thread never touches Qt objects; the GUI
   receives `ControllerEvent`s through a queued Qt signal bridge.
6. **Responsiveness.** The UI thread never does serial I/O, file import > 1 MB, planning or emitting. These run off the UI thread (in a `ProcessPoolExecutor`, per A14) and
   report progress; the UI is never stalled > 50 ms (perf test with an event-loop latency probe).
7. **Robust loading.** Loaders validate size and structure before allocating. SVG parsing does not follow external references or entities. Zip
   members are whitelisted. Image pixel caps are enforced (data-model.md).
8. **Atomic persistence.** Every write goes to a temporary file, then `fsync`, then `os.replace`. A crash never leaves a half-written project, profile or batch state.
9. **No network**, no telemetry, no auto-update. `tests/security/test_no_network.py` blocks sockets except loopback during the suite.
10. **Dependencies are exactly those in research.md D1.** Adding one requires a research.md entry.
11. **Reusable tooling stays on disk:** `scripts/verify.sh`, `scripts/probe_machine.py`, `scripts/gen_golden.py`, `tests/fakes/fake_grbl.py`
    (the shipped `kerf.grbl.fake` is re-exported for tests).
12. **Cross-platform.** `pathlib` everywhere, no shell-outs, no POSIX-only APIs. Port names are not parsed for meaning.

## 6. Pre-build exhaustive test matrix

Tiers: `smoke` (<10 s, import + CLI help + one golden), `unit`, `integration` (multi-module, fake GRBL), `system` (CLI/GUI end-to-end on
fake GRBL, `pytest-qt` offscreen), `perf`, `stress`, `torture` (fault injection), `security`, `hil` (manual hardware run; **excluded from
verify.sh**, run from checklist `checklists/hil.md`). Markers are registered in `pyproject.toml`; `--strict-markers` is on.

### Units & geometry (`tests/unit/test_units.py`, `test_geometry.py`)
| ID | Dim | Case | Expected | Tier |
|---|---|---|---|---|
| U-01 | happy | `parse_length("25.4mm", IN)`, `("1in", MM)`, `("10", MM)`, `("10", IN)` | 25.4, 25.4, 10, 254 | unit |
| U-02 | happy | fractions `"3/8 in"`, `"1 1/2in"`, whitespace, `"1.5 IN"` | 9.525, 38.1, case-insensitive | unit |
| U-03 | boundary | `"0"`, `"-5mm"` (allowed by parse; callers validate), `"1e3mm"`, very large `"1e9"` | 0, -5, 1000; finite | unit |
| U-04 | negative | `""`, `"abc"`, `"10 cm"`, `"1/0 in"`, `"nan"`, `"inf"`, `"10mmm"` | `UnitParseError` naming the input | unit |
| U-05 | property | `from_mm(to_mm(v,u),u) ≈ v` and `format→parse` round-trip within display precision | hypothesis, 1e-9 rel | unit |
| G-01 | happy | compose/invert/apply: translate, rotate 90°, mirror, scale | exact within 1e-12 | unit |
| G-02 | negative | invert scale 0 | `SingularTransformError` | unit |
| G-03 | happy | `flatten_path` M/L/H/V/C/S/Q/T/A/Z, relative + absolute | point sets match reference | unit |
| G-04 | boundary | tolerance: circle r=0.5 and r=500; max deviation ≤ tol; segment count bounded | ≤ tol; < 10k pts | unit |
| G-05 | negative | malformed `d` (`"M 0"`, `"L 1 2"` w/o M, NaN, 1 MB of garbage) | `PathSyntaxError`; < 1 s | unit/security |
| G-06 | boundary | arcs with rx=0, huge radii, zero-length segments | degenerate → line / dropped, no NaN | unit |

### Document & project I/O (`tests/unit/test_document.py`, `tests/integration/test_project_io.py`)
| ID | Dim | Case | Expected | Tier |
|---|---|---|---|---|
| D-01 | happy | save→load every shape kind + image asset | equal models; asset bytes identical | integration |
| D-02 | idempotent | save twice | identical bytes (zip timestamps fixed, sorted members) | integration |
| D-03 | negative | unknown `kind`, missing fields, layer_id refers to missing layer, power_min>power_max | `ProjectLoadError` with JSON path | unit |
| D-04 | version | `schema_version` 0 (fixture) migrates; 2 → `SchemaVersionError` | as stated | unit |
| D-05 | security | zip with `../evil`, absolute path, symlink entry, extra member, 2 GB declared size (zip bomb), 1e5 members | `ProjectLoadError`, nothing written outside, < 1 s | security |
| D-06 | fault | disk full / permission denied mid-save (monkeypatched `os.replace` and write raising) | original file intact; typed error | torture |
| D-07 | happy | autosave writes to data dir; recovery offered when autosave newer than file | prompt data correct | integration |

### Planning (`tests/unit/test_plan_*.py`)
| ID | Dim | Case | Expected | Tier |
|---|---|---|---|---|
| P-01 | happy | each primitive → polylines with transform; rect corner_radius; star | bounds match analytic | unit |
| P-02 | happy | line mode: passes=3 → path repeated 3×; F, power from settings | exact move list | unit |
| P-03 | ordering | inner_first: holes cut before the outer contour that contains them; nested 3 deep | containment order respected | unit |
| P-04 | ordering | optimize: nearest-neighbour travel ≤ naive travel on random set (hypothesis) | never worse | unit |
| P-05 | kerf | +0.1 offset grows rect 0.2 mm; −offset shrinks; offset collapsing a shape → warning, shape skipped | as stated | unit |
| F-01 | fill | square 10×10, interval 1, angle 0 → 10/11 scanlines bidir alternating, overscan travel at power 0 | exact | unit |
| F-02 | fill | even-odd: donut leaves hole unburned; overlapping shapes on same layer | hole has zero burn moves | unit |
| F-03 | fill | angle 45/90/135 rotation correct; interval 0.01 on 100×100 bounded count | geometry property | unit |
| F-04 | negative | open path on fill layer | `OPEN_PATH_FILL` warning, path ignored | unit |
| R-01 | raster | 4×4 checker at threshold → expected on/off runs; white runs → rapids/skip | exact | unit |
| R-02 | raster | grayscale mode: pixel 0 → power_max, 255 → 0 (not min) , mid → linear between min/max | exact | unit |
| R-03 | raster | floyd/jarvis deterministic (golden), negative flag inverts | golden | unit |
| R-04 | raster | DPI resample: 254 DPI over 10 mm → 100 lines; interval derived from DPI | count | unit |
| R-05 | boundary | 1×1 image, all-white image (no burn moves → EMPTY_LAYER), rotated placement | as stated | unit |
| R-06 | memory | 200×200 mm @ 254 DPI → generator; peak RSS < 400 MB (A12) | perf | perf |
| J-01 | origin | absolute: no shift. user_origin + anchor `bl`/`mc`/`tr`: bounds anchor lands at (0,0) | exact | unit |
| J-02 | origin | current_position needs `current_wpos`; missing → preflight `CURRENT_POS_UNKNOWN` | block | unit |
| J-03 | registration | registration affine applied to all toolpaths; preview bounds follow | exact | unit |
| J-04 | rotary | y_scale multiplies Y only; travel and burn; X untouched | exact | unit |
| J-05 | estimate | est_seconds for 100 mm line @ 600 mm/min ≈ 10 s (±5% with accel) | within | unit |
| J-06 | determinism | `plan_job` twice, shuffled dict insertion order of layers' unused fields | identical | unit |

### G-code (`tests/unit/test_gcode_*.py`, `tests/golden/`)
| ID | Dim | Case | Expected | Tier |
|---|---|---|---|---|
| E-01 | happy | header/footer contract (§4.3) | exact lines | unit |
| E-02 | happy | modal suppression: F/S only on change; G0 for power 0 | exact | unit |
| E-03 | boundary | power 0.0004 with s_max 1000 → S0 → emitted as G0 travel; power 1.0 → S1000; s_max 255 | as stated | unit |
| E-04 | invariant | output never contains `G20`, `G28`, `$`, `Z`, lines > 70 chars, `-0.000`, `nan`, `inf` | property over random plans | unit |
| E-05 | round-trip | `parse_gcode(emit_gcode(plan))` == plan moves (within 10^-decimals) | hypothesis | unit |
| E-06 | golden | 12 golden projects (each primitive, fill, raster, rotary, registration, origins) byte-identical on all OSes | equal | smoke(1)/unit |
| E-07 | parse neg | `G2` arc, `G20`, unknown words, garbage → `GcodeParseError(line_no)`; comments `;` and `()` ignored | as stated | unit |
| E-08 | air | air M8 profile: `M8` before air layers, `M9` after and at end; manual → none | exact | unit |
| E-09 | preflight | each block/warn code triggered by a minimal fixture; clean job → [] | per code | unit |

### GRBL protocol, streamer, controller (`tests/unit/test_grbl_*.py`, `tests/integration/test_controller.py`)
| ID | Dim | Case | Expected | Tier |
|---|---|---|---|---|
| Q-01 | happy | parse `ok`, `error:20`, `ALARM:1`, welcome `Grbl 1.1f ['$' for help]`, `$110=10000.000`, `[MSG:..]`, `[GC:..]`, `[OPT:V,15,128]` | typed msgs | unit |
| Q-02 | happy | status variants: MPos only, WPos only, with WCO, `Hold:0`, `Door:1`, `Bf:15,128`, `FS:`, `F:`, `Ov:`, `Pn:XYZ` | fields set; wpos derived from mpos−wco | unit |
| Q-03 | negative | truncated `<Idle|MPos:1,2`, binary junk, 10 kB line, empty, `\r\n` variants | `Unknown`, never raises (hypothesis fuzz) | unit/security |
| S-01 | happy | streamer char-count: never exceeds rx_buffer−1 in flight; acks matched FIFO | property | unit |
| S-02 | boundary | line exactly rx_buffer−1 long; line longer than buffer → `ValueError` before send | as stated | unit |
| S-03 | negative | ack with nothing pending → `StreamerDesync` | raises | unit |
| S-04 | ping-pong mode | one in flight max | property | unit |
| C-01 | happy | connect to FakeGrbl: reads welcome, `$$`, `$I`; state READY; settings cached | events in order | integration |
| C-02 | happy | run 5k-line job; progress monotonic; JobFinished(ok=True); FakeGrbl never overflowed | as stated | integration |
| C-03 | pause/resume/stop | `!` → HOLD; `~` → RUN; stop → `!` → Hold:0 (≤2 s) → `^X` → welcome → READY; no ALARM:3 on the no-homing profile; nothing sent between `^X` and the welcome | state + fake log | integration |
| C-04 | error | FakeGrbl `error_on_line=100` → job stops, GrblErrorEvent(line_index=100), no further lines sent | as stated | integration |
| C-05 | alarm | alarm mid-job → AlarmEvent, state ALARM, job not resumable; `unlock()` → READY | as stated | integration |
| C-06 | jog | jog emits `$J=G91 G21 X.. Y.. F..`; jog_cancel sends 0x85; jog rejected in RUNNING | fake log | integration |
| C-07 | home | `has_homing=false` / `$22=0` → home() raises `CapabilityError` without sending | as stated | integration |
| C-08 | fire | fire(50%, 60 s) clamped to 1%, 10 s; auto-off at cap (fake clock); M5 S0 always sent last | fake log | integration |
| C-09 | frame | frame sends rectangle with power 0 (G0/G1 S0) by default | fake log | integration |
| C-10 | console | send_command while RUNNING → rejected; `$$` while READY → settings refreshed | as stated | integration |
| C-11 | threading | 1000 random API calls from 4 threads during a job: no deadlock (timeout 30 s), no exception, invariants hold | stress | stress |
| T-01 | fault | transport drop mid-job → Disconnected event, state DISCONNECTED, JobFinished(ok=False, "disconnected") within 2 s | torture |
| T-02 | fault | garbled 1% of responses → job aborts cleanly with StreamerDesync or completes; never silent misalignment | torture |
| T-03 | fault | device stall 5 s (no acks) → status poll times out → warn event; no new lines sent; user stop works | torture |
| T-04 | fault | exception inside on_event callback → logged, controller keeps running | torture |
| T-05 | fault | reset during RUN → welcome mid-stream → job aborted, streamer cleared | torture |

### Config, presets, materials (`tests/unit/test_config.py`, `tests/integration/test_materials.py`)
| ID | Dim | Case | Expected | Tier |
|---|---|---|---|---|
| M-01 | happy | bed size entered as `15.75 in` stored as 400.05 mm; displayed back as 15.750 in | exact | unit |
| M-02 | happy | bundled A5 profile loads; user copy overrides by id; bundled is read-only | as stated | unit |
| M-03 | negative | bed ≤ 0, s_max 0, unknown origin, baud not in standard list | ValidationError | unit |
| M-04 | presets | save/rename/delete; duplicate name per mode rejected; apply to layer copies settings | as stated | unit |
| M-05 | db happy | first open seeds; search by text/category; upsert recipe; recipes() filtered by laser profile | as stated | integration |
| M-06 | db constraints | duplicate material (name,thickness), recipe op invalid, settings_json invalid → error; cascade delete | as stated | integration |
| M-07 | db io | export→import into empty DB round-trip equal; import conflict keep vs `--overwrite` | report counts | integration |
| M-08 | db fault | DB file corrupt / locked / read-only dir → typed error, app runs with materials disabled | torture |
| M-09 | db migrate | user_version 0 → 1; future version → refuse to open, never modify | as stated | integration |

### Rotary, registration, vision, import (`tests/unit/test_rotary.py`, `test_registration.py`, `tests/integration/test_vision.py`, `test_import_*.py`)
| ID | Dim | Case | Expected | Tier |
|---|---|---|---|---|
| X-01 | happy | `initial_y_scale(3200, 20, 80)` = 3200/(π·20·80) | exact | unit |
| X-02 | calib | `calibrated_y_scale(s, 100, 98)` = s·100/98; measured 0 / ratio 3 → ValueError | as stated | unit |
| X-03 | preflight | rotary enabled + `$22=1` → ROTARY_HOMING_ENABLED block; design height > π·D_obj → OVER_CIRCUMFERENCE warn | as stated | unit |
| X-04 | golden | rotary golden project byte-identical | equal | unit |
| K-01 | happy | 1 pt translate; 2 pts rigid recovers 30° + offset exactly; 3+ noisy pts residual ≈ noise σ | within 1e-9 / 3σ | unit |
| K-02 | negative | 0 pts, mismatched lengths, coincident points, 3 collinear for similarity, scale 1.5 | `RegistrationError` with reason | unit |
| K-03 | property | fit(apply(T, pts)) recovers T (hypothesis over rigid T) | 1e-6 | unit |
| V-01 | lens | synthetic chessboard renders with known K/dist (fixtures `tests/fixtures/camera/`) → rms < 0.5 px; < 10 frames → error | as stated | integration |
| V-02 | align | synthetic homography + 6 pts + 1 outlier → RANSAC recovers; residual < 0.1 mm; 3 pts → error | as stated | integration |
| V-03 | targets | detect_crosses on rendered target image finds all within 1 px; on blank image returns [] | as stated | integration |
| V-04 | overlay | warp_to_bed output size = bed·px_per_mm; known pixel maps to known mm | ±1 px | integration |
| V-05 | fault | camera read returns None/raises → CameraService emits `CameraLost`, overlay keeps last frame, no crash | torture |
| I-01 | svg | units (px@96dpi, mm, in, viewBox), transforms, groups, `<use>`, stroke colors → layers by color | dims ±0.01 mm | integration |
| I-02 | dxf | LINE, LWPOLYLINE (bulge), CIRCLE, ARC, SPLINE, INSERT blocks; $INSUNITS mm/in/unitless (ask→default mm) | dims | integration |
| I-03 | image | png/jpg/bmp grayscale + alpha (alpha → white); EXIF rotation honored; DPI metadata → size | as stated | integration |
| I-04 | security | SVG with XXE, billion-laughs, external `xlink:href` http/file, 50 MB path; PNG decompression bomb (> 100 MP) | rejected or safely ignored; no network; < 2 s | security |
| I-05 | text | text outline cached on edit; doc loads & plans with font absent (CLI, no Qt) | same G-code | system |

### App, CLI, batch, GUI (`tests/system/`, `tests/integration/test_batch.py`)
| ID | Dim | Case | Expected | Tier |
|---|---|---|---|---|
| L-01 | smoke | `kerf --help`, every subcommand `--help` exits 0 | as stated | smoke |
| L-02 | happy | `kerf gcode golden1.kerf -o out.nc` == golden; `kerf preview` writes PNG of expected size | equal | system |
| L-03 | safety | `kerf run` without `--confirm-safety` → exit 2, nothing sent (fake port) | as stated | system |
| L-04 | happy | `kerf run --port fake://` completes job against FakeGrbl; exit 0 | as stated | system |
| L-05 | negative | bad project path, invalid unit in `--origin-offset 1furlong`, unknown machine id → exit 1 with one-line error, no traceback | as stated | system |
| L-06 | parity | `test_surface_parity`: every registry command in GUI+CLI per table | pass | unit |
| B-01 | happy | batch 2 jobs × 2 copies, prompts auto-continue → 4 runs; state file lists 4; an operator pause before every copy after the first even without file prompts (owner decision 2026-12-05) | as stated | integration |
| B-02 | resume | fail at job 2 copy 1 (fake error) → state shows 2 completed; `--resume` runs remaining 2 only | as stated | integration |
| B-03 | negative | batch project path escapes batch dir (`../x.kerf`, absolute), missing file, schema 2, copies 0 | rejected before any motion | integration/security |
| B-04 | resume guard | batch file edited after partial run → resume refused (sha mismatch) | as stated | integration |
| B-05 | abort | prompt returns False → batch stops at boundary; state persisted | as stated | integration |
| B-07 | progress events | 2-job batch → `copy`/`waiting` events in order with job, copy and file name only; a raising callback never breaks the batch | as stated | integration |
| B-08 | dock status | Machine dock `machine_batch_status` hidden before; shows job/copy and the waiting text at a pause; hidden after done, stop, failure and disconnect | as stated | system (GUI) |
| W-01 | testgrid | `testgrid` 5×5 power×speed produces 25 squares + labels on separate low-power layer; settings exact | as stated | unit |
| UI-01 | gui | draw each primitive with mouse in pytest-qt; undo/redo restores model exactly | model equality | system |
| UI-02 | gui | switch display unit mm↔in: rulers, property fields, jog steps update; model unchanged | as stated | system |
| UI-03 | gui | connect to FakeGrbl through GUI; jog buttons; job run shows progress; stop; laser-off last | fake log | system |
| UI-04 | gui | event-loop latency probe during 50k-line job stream + 5 Hz status: max stall < 50 ms | perf |
| UI-05 | gui | start-job wizard blocks Start until safety ack + preflight clean; shows each issue | as stated | system |
| UI-06 | gui | canvas pan/zoom with 5k shapes: frame time p95 < 16 ms | perf |
| SEC-01 | security | socket guard: suite runs with non-loopback connect → error | pass | security |
| SEC-02 | security | layering test: no PySide6 import in core packages | pass | unit |
| PERF-01 | perf | 100k-segment vector job emit < 2 s | perf |

**Count:** the matrix IDs above plus the A-series additions in §10. `scripts/verify.sh` counts the IDs with `grep -c` against `tests/` markers (`@pytest.mark.case("P-01")`) and fails if any matrix ID has no test.

## 7. Tasks

Every task: write the listed tests first and confirm they fail for the stated reason; implement the minimum; run the verify command;
commit. `[P]` marks tasks that can run in parallel with the previous one once their dependencies are done.

### Task 1: Scaffold repo, tooling and the verification gate
**Files:** `pyproject.toml` (deps from D1, markers, ruff, mypy strict for `kerf/{core,plan,gcode,grbl,registration,vision}`), `scripts/verify.sh`,
`kerf/__init__.py`, `kerf/__main__.py`, `tests/conftest.py` (socket guard, `QT_QPA_PLATFORM=offscreen`), `tests/unit/test_layering.py`, `.gitignore`, `README.md` stub, `git init`.
**Produces:** `scripts/verify.sh [--quick|--only <pattern>|--tier <t>]`: ruff → mypy → pytest by tier; non-zero on any failure; prints a per-tier summary.
- [ ] Tests: SEC-01, SEC-02 (seed each with a deliberately violating fixture module to prove the guard fires), L-01 limited to top-level `kerf --help`
- [ ] Implement scaffold; `uv` for env + lockfile (venv in repo `.venv`, never `/tmp`)
- [ ] Verify: `scripts/verify.sh --quick` → all pass

### Task 2: Read-only hardware probe tool  `[P]` (needs only Task 1)
**Files:** `scripts/probe_machine.py`, `docs/hardware/README.md`
**Produces:** `python scripts/probe_machine.py --port /dev/ttyUSB0 -o docs/hardware/a5-probe.json`. It sends only
`$I`, `$$`, `$G` and `?` (no soft reset) and records the welcome banner, which many boards send when the port opens. **It sends no motion and no `$n=` writes.** The output resolves the research.md unknowns table.
- [ ] Test (unit, with a scripted fake serial): only allowed commands written; JSON shape
- [ ] Run against the real A5 (owner) and commit the JSON, which becomes the fixture for C-01 and for the A5 profile values

### Task 3: Units and geometry
**Files:** `kerf/core/{units,geometry,errors}.py`, `tests/unit/test_units.py`, `tests/unit/test_geometry.py`
**Produces:** §4.1 contracts; `KerfError` hierarchy (`UnitParseError`, `PathSyntaxError`, `SingularTransformError`, …)
- [ ] Tests U-01..U-05, G-01..G-06
- [ ] Implement (own SVG path parser and flattener; adaptive subdivision for béziers and arcs)
- [ ] `scripts/verify.sh --only "units or geometry"`

### Task 4: Document model, assets and the project file
**Files:** `kerf/core/{document,assets,project,atomic}.py`, `tests/unit/test_document.py`, `tests/integration/test_project_io.py`, `tests/security/test_project_zip.py`, `tests/torture/test_project_faults.py`, `tests/fixtures/projects/v0_*.json`
**Produces:** data-model.md `Document` + §4.6 `save_project`/`load_project`/`AssetStore`; `atomic_write(path, bytes)`
- [ ] Tests D-01..D-06
- [ ] Implement; zip with fixed timestamps (1980-01-01) and sorted members (D-02)
- [ ] `scripts/verify.sh --only "document or project"`

### Task 5: Shapes → polylines; line planner (with kerf offset)
**Files:** `kerf/plan/{ir,shapes,line}.py`, `tests/unit/test_plan_line.py`
**Produces:** `Move`, `Toolpath`, `PlanWarning`, `shape_to_polylines`, `plan_line` (§4.2)
- [ ] Tests P-01..P-05
- [ ] Implement: containment tree for inner-first; greedy nearest-neighbour with start-point choice on closed paths; pyclipper offset
- [ ] `scripts/verify.sh --only plan_line`

### Task 6: Fill planner  `[P]` with Task 7
**Files:** `kerf/plan/fill.py`, `tests/unit/test_plan_fill.py`
**Produces:** `plan_fill`
- [ ] Tests F-01..F-04
- [ ] Implement: rotate polys by −angle, even-odd scanline intersection, bidirectional, overscan as power-0 G1 at the same feed (keeps speed constant), rotate back
- [ ] `scripts/verify.sh --only plan_fill`

### Task 7: Raster planner
**Files:** `kerf/plan/raster.py`, `tests/unit/test_plan_raster.py`, `tests/perf/test_raster_mem.py`, `tests/golden/raster_*.npy`
**Produces:** `plan_raster` (lazy iterator; resamples one row at a time)
- [ ] Tests R-01..R-06
- [ ] Implement dithers on a resampled array (one pass over the whole image is fine for memory at the R-06 size); emit row by row; skip blank rows and runs
- [ ] `scripts/verify.sh --only raster`

### Task 8: Job planner, transforms and estimate
**Files:** `kerf/plan/{job,rotary,estimate}.py`, `tests/unit/test_plan_job.py`, `tests/unit/test_rotary.py`
**Produces:** `plan_job`, `JobContext`, `apply_job_transforms`, `initial_y_scale`, `calibrated_y_scale`, `rotary_test_doc`
- [ ] Tests J-01..J-06, X-01, X-02
- [ ] Implement order: per layer (output=true, list order) → shapes → mode planner → passes; then **registration (doc coords) XOR anchor/origin shift** → rotary scale + feed scale (A4, A10)
- [ ] `scripts/verify.sh --only "plan_job or rotary"`

### Task 9: G-code emitter, parser, preflight and golden files
**Files:** `kerf/gcode/{emit,parse,preflight}.py`, `scripts/gen_golden.py`, `tests/golden/*.kerf|*.nc`, `tests/unit/test_gcode_*.py`, `tests/perf/test_emit_perf.py`
**Produces:** §4.3. `gen_golden.py` regenerates golden files **only** with `--accept`, and prints a diff otherwise
- [ ] Tests E-01..E-09, X-03, X-04, PERF-01
- [ ] Implement; the golden set (12 projects) is created by `gen_golden.py --accept` and **reviewed by hand** before commit
- [ ] `scripts/verify.sh --only "gcode or golden"`

### Task 10: GRBL protocol parser and tables  `[P]` (needs only Task 3)
**Files:** `kerf/grbl/protocol.py`, `tests/unit/test_grbl_protocol.py`
**Produces:** `MachineState`, `StatusReport`, `GrblMsg` variants, `parse_line`, `ERROR_TEXT`, `ALARM_TEXT`, `RT`
- [ ] Tests Q-01..Q-03 (+ use real lines from `docs/hardware/a5-probe.json` once Task 2 lands)
- [ ] `scripts/verify.sh --only grbl_protocol`

### Task 11: Transports and the FakeGrbl simulator
**Files:** `kerf/grbl/{transport,fake,ports}.py`, `tests/unit/test_fake_grbl.py`
**Produces:** `Transport`, `SerialTransport`, `FakeGrbl`, `FakeFaults`, `list_ports`; URL scheme `fake://?homing=0&rx=128&time_scale=0` accepted wherever a port is
- [ ] Tests: FakeGrbl answers the protocol per GRBL 1.1 docs (welcome, ok/error, `$$`, `$J`, `?`, realtime bytes, overflow assertion)
- [ ] `scripts/verify.sh --only fake_grbl`

### Task 12: Streamer and Controller
**Files:** `kerf/grbl/{streamer,controller}.py`, `tests/unit/test_streamer.py`, `tests/integration/test_controller.py`, `tests/stress/test_controller_threads.py`, `tests/torture/test_controller_faults.py`
**Produces:** §4.4 `Streamer`, `Controller`, `ControllerEvent`, `JobHandle`, `CapabilityError`
- [ ] Tests S-01..S-04, C-01..C-11, T-01..T-05 (fake clock injected; `time_scale=0` makes the fake instant)
- [ ] Implement a single I/O thread with an inbound command queue; realtime bytes are written immediately under a write lock; the status poller runs on the same thread
- [ ] `scripts/verify.sh --tier integration --tier stress --tier torture --only controller`

### Task 13: Config, machine profiles and presets  `[P]` (needs Task 4)
**Files:** `kerf/core/config.py`, `kerf/data/machines/atomstack-a5.json`, `tests/unit/test_config.py`
**Produces:** load/save/list for `AppPrefs`, `MachineProfile` (bundled + user), `PresetLibrary`; the A5 profile with `verified` flags set from Task 2's probe JSON
- [ ] Tests M-01..M-04
- [ ] `scripts/verify.sh --only config`

### Task 14: Material database  `[P]` with Task 13
**Files:** `kerf/materials/{db,seed}.py`, `kerf/data/materials_seed.json`, `tests/integration/test_materials.py`, `tests/torture/test_materials_faults.py`
**Produces:** `MaterialDB` (§4.6). Seed covers basswood/plywood 3 mm, MDF 3 mm, cardboard, kraft paper, leather, black acrylic (engrave only),
anodized aluminium (engrave), slate, and painted/coated tumbler (rotary). **Every seeded recipe has `verified=0`, `source='seed: starting point — run a test grid'`.**
- [ ] Tests M-05..M-09
- [ ] `scripts/verify.sh --only materials`

### Task 15: App services, command registry and CLI
**Files:** `kerf/app/{context,services,commands,batch}.py`, `kerf/cli.py`, `tests/system/test_cli.py`, `tests/unit/test_surface_parity.py`, `tests/integration/test_batch.py`
**Produces:** §4.6 services, §4.7 registry, every CLI row from the surface table, and `BatchRunner` with state file
- [ ] Tests L-01..L-06, B-01..B-05, W-01 (the `testgrid` generator lives in `kerf/app/workflows.py`)
- [ ] `scripts/verify.sh --tier system --only cli` and `--only batch`

### Task 16: GUI shell and canvas
**Files:** `kerf/gui/{app,main_window,canvas,items,undo,signals}.py`, `kerf/qtbridge/{fonts,images}.py`, `tests/system/test_gui_canvas.py`, `tests/perf/test_canvas_perf.py`
**Produces:** a main window with docks (Layers, Properties, Machine, Console, Camera). The canvas scene uses **mm with Y up** (machine frame; the view flips Y).
It shows the bed and the honeycomb fixture outline, rulers and grid in the display unit, and zooms to cursor. Every model mutation goes through `QUndoStack` commands wrapping `DocumentService`
- [ ] Tests UI-02, UI-06, undo/redo part of UI-01
- [ ] `scripts/verify.sh --only gui_canvas`

### Task 17: GUI tools, properties, layers, presets and material picker
**Files:** `kerf/gui/{tools,properties,layers_panel,material_dialog,preset_menu,text_tool}.py`, `tests/system/test_gui_tools.py`
**Produces:** draw tools for each primitive, a text tool (resolves the outline through `qtbridge.fonts`, D5), align/distribute, group,
numeric entry that accepts unit strings (`parse_length`), and layer settings that apply a preset or recipe and save as one
- [ ] Tests UI-01, I-05 (GUI half)
- [ ] `scripts/verify.sh --only gui_tools`

### Task 18: GUI machine control, preview and start-job wizard
**Files:** `kerf/gui/{machine_panel,jog_pad,console,preview_window,job_wizard,controller_bridge}.py`, `tests/system/test_gui_machine.py`, `tests/perf/test_ui_latency.py`
**Produces:** port picker (auto-ranks CH340/CP210x), connect, status DRO in the display unit, home (disabled when the machine has no homing switches), unlock, jog pad,
set origin, go-to, frame, hold-to-fire, run/pause/stop, progress and ETA, and a preview window drawn from parsed G-code with a time scrubber.
The wizard runs: safety ack (eyewear rated for the laser wavelength, air assist, fire watch) → focus reminder (fixed focus: set height with the gauge; honeycomb +22 mm) → air
(manual: "turn pump on") → preflight list → frame → start
- [ ] Tests UI-03, UI-04, UI-05
- [ ] `scripts/verify.sh --only gui_machine`

### Task 19: Importers  `[P]` (needs Tasks 4 and 5)
**Files:** `kerf/importers/{svg,dxf,image,safe_xml}.py`, `tests/integration/test_import_*.py`, `tests/security/test_import_hostile.py`, `tests/fixtures/import/`
**Produces:** `import_file(path, doc, assets) -> ImportResult(shapes, layers_created, warnings)`. SVG stroke/fill colour → layer (created if missing)
- [ ] Tests I-01..I-04
- [ ] `scripts/verify.sh --only import`

### Task 20: Rotary (R3) end to end
**Files:** `kerf/gui/rotary_dialog.py`, `kerf/app/workflows.py` (rotary calibration flow), `tests/system/test_rotary_flow.py`
**Produces:** document rotary settings UI (choose R3 hardware → steps and roller pre-filled; object diameter → circumference shown); canvas shows
the wrap height band; calibration wizard (burn `rotary_test_doc`, enter measured length, store `y_scale`, `calibrated=true`); a warning if a
rotary job is started with `calibrated=false`; jog in Y labelled "rotate"
- [ ] Tests: system flow on FakeGrbl (calibrate → y_scale stored → golden G-code scaled); X-03 surfaced in the wizard
- [ ] `scripts/verify.sh --only rotary`

### Task 21: Camera  `[P]` with Task 20 (needs Tasks 13 and 16)
**Files:** `kerf/vision/{source,lens,align,overlay,targets}.py`, `kerf/app/camera_service.py`, `kerf/gui/{camera_dock,camera_wizard}.py`,
`tests/integration/test_vision.py`, `tests/torture/test_camera_faults.py`, `tests/fixtures/camera/` (generated by `scripts/gen_camera_fixtures.py`, deterministic)
**Produces:** §4.5 vision contracts. The camera runs in its own thread with frames throttled to ≤ 10 fps for the overlay. The overlay is a canvas background item with opacity control,
and live or snapshot mode. The wizard has two parts: lens calibration (capture ≥10 chessboard views) and alignment (burn the targets doc → capture → detect or click → solve → save under the
current setup profile, flat/honeycomb/rotary)
- [ ] Tests V-01..V-05
- [ ] `scripts/verify.sh --only vision`

### Task 22: Registration
**Files:** `kerf/registration/fit.py`, `kerf/gui/registration_dialog.py`, `tests/unit/test_registration.py`, `tests/system/test_registration_flow.py`
**Produces:** `fit_points`. The dialog flow: pick N design points (snap to shape vertices) → for each, jog to the feature (fire pointer optional) and
click "capture current position", or click the feature in the camera overlay → solve → show residual → apply to `job.registration`.
The CLI takes `--register points.json`, which holds `{design:[[x,y]…], machine:[[x,y]…], mode}`
- [ ] Tests K-01..K-03, system flow on FakeGrbl
- [ ] `scripts/verify.sh --only registration`

### Task 23: Batch window and workflow polish
**Files:** `kerf/gui/{batch_window,testgrid_dialog}.py`, `kerf/app/workflows.py` (interval test, engrave-then-cut helper), `tests/system/test_gui_batch.py`
**Produces:** a GUI batch queue that edits, saves and loads `.kerfbatch.toml` and runs through the same `BatchRunner` with a modal operator prompt; test grid and
interval-test dialogs; autosave and crash recovery (D-07)
- [x] Tests: GUI batch drives B-01 scenario; D-07
- [x] `scripts/verify.sh`

### Task 24: Packaging and CI on 3 OSes
**Files:** `.github/workflows/ci.yml` (ubuntu, windows, macos × py3.12; pinned action SHAs; `permissions: contents: read`), `packaging/kerf.spec` (PyInstaller), `docs/install.md`
**Produces:** CI runs `scripts/verify.sh` on all 3 OSes (golden G-code compared on each). Tag builds produce per-OS artifacts. On Linux the docs note the
serial permission (`dialout` group); on Windows, the CH340 driver; on macOS, camera permission
- [ ] `scripts/verify.sh` green on all three runners

### Task 25: Hardware-in-the-loop acceptance (owner, real A5)
**Files:** `docs/specs/001-kerf-laser-app/checklists/hil.md`, `docs/hardware/a5-hil-results.md`
- [ ] Run the checklist: connect / `$$` match; origin corner; jog directions; frame accuracy (±0.5 mm against a ruler); fire pointer auto-off;
      stop during a burn leaves the laser off; USB-unplug behaviour; 50×50 mm cut through 3 mm basswood; test grid; camera alignment residual ≤ 1 mm;
      registration on a placed coaster; R3 calibration ±0.5 mm on a can; 3-copy batch with prompts
- [ ] Turn verified facts into profile `verified=true` and research.md updates (as-built)

### Task 26: Headless job server (A28)  `[P]` with Task 18 (needs Task 15)
**Files:** `kerf/server/{__init__,protocol,queue,server,client}.py`, `kerf/app/commands.py` (the `server` command), `tests/integration/test_server.py`,
`tests/security/test_server_hostile.py`, `tests/torture/test_server_faults.py`
**Produces:** the A28 contracts: `kerf server run|status|queue|submit|check|cancel|confirm|stop`, a newline-delimited JSON protocol over a Unix
socket and loopback TCP, a persistent job queue, and a burn that starts only after a local operator confirms through `JobService.start`
- [ ] Tests SV-01..SV-12
- [ ] `scripts/verify.sh --only server`

### Task 27: Linux installer and systemd user unit (A29)  `[P]` with Task 26
**Files:** `scripts/install.sh`, `packaging/linux/{kerf-server.service,kerf.desktop,60-kerf-laser.rules}`, `tests/system/test_installer.py`, `docs/user/installation.md`
**Produces:** the A29 installer: per-user or prefix install of `kerf`, `kerf-gui` and the server unit, with `--dry-run` and `--uninstall`
- [ ] Tests IN-01..IN-06
- [ ] `scripts/verify.sh --only installer`

**Dependency graph (amended, A16):** 1 → {2, 3}; 3 → {4, 10}; 4 (now also owns `MachineProfile`/`Fixture`/`RotarySettings` models) → {5, 13, 14};
3 → 8b (`registration/fit.py` core, K-01..K-03); 5 → {6, 7, 19}; {6, 7, 8b, 10} → 8 → 9; 10 → 11 → 12; {9, 12, 13, 14} → 15 → 16 → 17 → 18;
{18, 8} → 20; {16, 13} → 21 (owns `CameraCalibration` persistence); {18, 21} → 22 (GUI dialog only); {15, 18} → 23; 23 → 24 → 25; 15 → 26 → 27 (A28, A29).
Task 13 uses `tests/fixtures/a5-probe.sample.json` until the owner's Task 2 probe lands; it never blocks on hardware. No task depends on a later-numbered task.

**Milestones the owner can see:** after Task 9, `kerf gcode` works (files can be burned with another sender). After Task 15, `kerf run` burns from the CLI.
After Task 18 the GUI is usable for flat-bed jobs. Tasks 20–23 add rotary, camera, registration and batch.

## 8. Threat & failure model

| Threat / failure | Likelihood | Impact | Mitigation |
|---|---|---|---|
| Laser left firing while stationary (stall, hold, crash, USB drop) | Med | **Severe** (fire) | `M4` default (D3); `M5 S0` on every exit path; fire timer + hold-to-fire; `stop` = hold + reset; HIL verifies. Accepted residual risk: GRBL executes whatever is already buffered after the host dies, so the operator must stay present (stated in the wizard) |
| `$32=0` (laser mode off) → pauses at every vertex with the beam on | Med | High (burn marks, fire) | preflight block `LASER_MODE_OFF` |
| S-max mismatch → wrong power (`$30=255` vs 1000) | Med | High | preflight block `S_MAX_MISMATCH` |
| Job outside the bed or fixture; rotary over-wrap | Med | Med | `OUT_OF_BED` block; `FIXTURE_OUTSIDE`, `OVER_CIRCUMFERENCE` warn; frame before run (wizard) |
| Rotary job run with homing on, or with the flatbed scale | Med | Med (ruined part) | `ROTARY_HOMING_ENABLED` block; per-document rotary flag shown in a status bar badge; `calibrated=false` warning |
| Wrong units (inch file treated as mm) | Med | Med | mm internally (D2); DXF `$INSUNITS` honoured, unitless → ask; display badge |
| Streamer desync (garbled ack) | Low | High (misplaced burns) | FIFO ack matching, `StreamerDesync` → stop; T-02 |
| GRBL `error:N` mid-job | Med | Med | stop the job (never skip); report the line number and text |
| Hostile project/SVG/DXF/image | Low | Med | §5.7 limits; security tier I-04, D-05 |
| Crash mid-save | Low | Med | atomic writes (§5.8), D-06 |
| Corrupt or locked material DB | Low | Low | typed error; app runs without the library (M-08) |
| Camera unplugged or slow | Med | Low | its own thread, `CameraLost` event, last frame kept (V-05) |
| Camera alignment wrong for the current height | Med | Med | per-setup profile alignment; active profile shown on the overlay; stale-alignment warning when the fixture changes |
| Unverified hardware facts (R3 steps, roller Ø, air control) | High | Med | placeholders flagged `verified=false`; calibration wizard; Task 2 + Task 25 |
| Seed material settings wrong for the operator's unit | High | Low–Med | `verified=0` + `UNVERIFIED_RECIPE` warn + test-grid workflow |
| UI freeze during a job (operator can't stop) | Low | High | §5.6; Esc and Stop map straight to `Controller.stop()` (a non-blocking realtime write); UI-04 |
| Batch resumed on the wrong file or mid-burn | Low | Med | sha guard; copy-boundary-only resume (B-02, B-04) |

## 9. Verification plan

```bash
scripts/verify.sh --quick          # ruff + mypy + smoke + unit           → expect "smoke: N passed, unit: N passed", exit 0
scripts/verify.sh                  # + integration, system, security, stress, torture, perf  → all tiers pass, exit 0
scripts/verify.sh --tier perf      # PERF-01 < 2 s, R-06 < 400 MB, UI-04 < 50 ms, UI-06 p95 < 16 ms
python scripts/gen_golden.py       # no diff vs tests/golden (exit 0); CI runs this on 3 OSes
kerf gcode tests/golden/rect_cut.kerf -o build/rect.nc && diff build/rect.nc tests/golden/rect_cut.nc
```

Expected at the end of Task 24: **every matrix ID (§6 + §10) has a `case` marker and passes**; `verify.sh` prints `matrix: N/N covered`. The pytest count is higher because cases are parameterized; record the exact number in
`docs/as-built.md` the first time it goes green. `--strict` coverage is switched on in `verify.sh` once Task 24 lands.
The HIL checklist (Task 25) is signed off manually with measured numbers.

## 10. Review amendments (binding)

These come from the adversarial review, numbered by finding. Each one adds or replaces the contract text or matrix cases named in it.

**A1 — Console and pointer gating (high).** `send_command` runs through `console_filter(line, state, ack) -> Allowed | Blocked(reason)`.
It always blocks `$RST`, `$N`, `$n=` (those go through `write_setting`). It blocks lines containing `M3`, `M4`, `S<n>` (n>0), `G0` or `G1`
unless `ack` is set and the state is READY. `fire()` and `frame()` raise `SafetyAckRequired` without the ack. New tests: **C-12** (filter table),
**C-13** (fire/frame without the ack; `run_job` without the ack too; the ack is cleared when a job ends however it ends and on disconnect, but not by frame; owner decisions 2026-12-04).

**A2 — Preflight ownership (high).** Preflight takes `doc`, `ctx` and the active `Fixture` (signature in §4.3). The active fixture comes from
`AppPrefs.setup_profile` → `MachineProfile.setup_profiles: dict[str, SetupProfile(fixture_id: str | None, camera_alignment: str)]`;
data-model.md is amended. `OVER_CIRCUMFERENCE` and `UNVERIFIED_RECIPE` are **PreflightIssue codes only**. Planner warnings keep
`OPEN_PATH_FILL`, `EMPTY_LAYER` and `TINY_SEGMENT`. `UNVERIFIED_RECIPE` reads `layer.material_recipe_id` through a `recipe_verified: Callable[[int], bool]` passed in `ctx`.

**A3 — Work frame & bed bounds without homing (high).** Convention: the canvas origin (0,0) is the bed corner named by
`MachineProfile.origin`. The canvas uses machine +X/+Y; the view mirrors it for display only. With `has_homing=false` the machine frame is
arbitrary, so `absolute` mode means "relative to the work origin the operator set at the bed corner". The wizard asks the operator to confirm the
head was at the corner when origin was set, and stores `origin_confirmed_at` per session. `OUT_OF_BED` checks `travel_bounds` (overscan included)
and is a block. Without a session origin confirmation, a **warn** `BOUNDS_UNVERIFIED` is added. New tests: **J-07**, **E-10**.

**A4 — Registration frame (high).** Registration fits map **document coordinates → work coordinates (pre-rotary-scale)**. If set, it
replaces the anchor/origin shift; it is not stacked with it. Captured machine points are WPos. In rotary mode, Y is divided by `y_scale` before
the fit. The capture records the WCO, and the run refuses with block `REGISTRATION_STALE` if the WCO changed since capture. Tests **K-04**, **K-05**.

**A5 — Safe-stop sequence (high).** `stop()`: send `!`. Poll `?` until `Hold:0` or `Idle` (timeout 2 s; on timeout send `^X` anyway and expect
ALARM:3). Then send `^X`, discard the in-flight count, and accept no writes until the welcome banner arrives (timeout 3 s → `Disconnected`).
If already Idle and not streaming, send `M5 S0` instead of resetting. `disconnect()` and app exit use the same sequence. Tests: C-03 (amended), **C-14**
(stop when Idle), **C-15** (controller-thread exception → safe-stop executed, §5.4c), **C-16** (app exit / disconnect while RUNNING).

**A6 — M3 layers (high).** `laser_on="M3"` adds preflight warn `CONSTANT_POWER` and a per-job confirmation. When the controller enters HOLD
while an M3 layer is active, it sends realtime **spindle stop (0x9E)**; on resume, GRBL restores it. §8's residual-risk row now names M3. Test **C-17**.

**A7 — Emitter modal rules (med).** G0 is used **iff** `feed is None`. Power-0 moves that have a feed are emitted as `G1 … S0` (overscan keeps constant
speed). Laser enable is always `M4 S0` / `M3 S0`, never bare. After `M5 S0` the emitter forgets the S and F modal state. Tests E-02/E-03 amended.

**A8 — Completion = Idle (med).** `JobFinished(ok=True)` fires only when every line is acked **and** the status reports `Idle` (timeout =
est remaining + 30 s → warn). The `go_to`, `frame` and `home` futures resolve on Idle. BatchRunner waits for `JobFinished`. Tests C-02 and B-01 assert the ordering.

**A9 — Copies in `current_position` mode (med).** BatchRunner snapshots WPos once per batch job. Before each copy after the first, it sends a
`$J=G90 G21 X.. Y.. F..` back to the snapshot and waits for Idle. Test **B-06**.

**A10 — Rotary feed scaling (med).** `apply_job_transforms` sets each move's F to `F_surface · |Δcommanded| / |Δsurface|`, keeping
true surface speed, and clamps it to `$111`/`$110`; the clamp is reported by preflight as warn `FEED_CLAMPED` (A2 ownership). `est_seconds` is recomputed after the transforms.
`RotarySettings.y_invert: bool = False` handles direction (scale stays positive). Tests **J-08**, **X-05**.

**A11 — Rotary preview (med).** The preview uses `parse_gcode(lines, y_scale=…)`, which divides Y by `y_scale` to show surface coordinates. The canvas shows
the wrap band. Test **X-06**: the round-trip of a rotary plan equals the pre-scale surface moves.

**A12 — Raster IR (med).** The raster toolpath is a `RasterRows` object (re-iterable; each row is numpy arrays `x0, x1, power`), not `Move`
objects. Bounds and the estimate are computed analytically from the rows. Dithering: Floyd–Steinberg uses Pillow's C implementation (`Image.convert("1")`); Jarvis uses a numpy row-wise kernel. Its speed is measured in Task 7 and, if too slow, Jarvis is marked "slow" in the UI rather than dropped. Targets are re-baselined in Task 7 from measurement: **< 15 s and < 400 MB
for 200×200 mm @ 254 DPI**; if measurement misses this, the target is revised in research.md, not silently.

**A13 — Serial bandwidth (med).** The raster planner merges same-power runs and enforces a minimum segment length of `line_interval_mm`.
Preflight warns `BANDWIDTH` when estimated bytes/s > 80% of `baud/10`. Image import checks the header dimensions before decoding and
downsamples at read time to the target DPI. Tests **R-07**, **E-11**.

**A14 — CPU work off the GIL (med).** Planning, emitting and dithering run in a `ProcessPoolExecutor` (spawn context; the inputs are pydantic
models and paths, so they pickle). UI-04 also probes latency during planning of R-06's job.

**A15 — Event coalescing (med).** The controller bridge coalesces `LineAcked`/`StatusUpdated` to ≤ 20 Hz for the UI. The console widget
keeps ≤ 5 000 lines (ring buffer); the full log goes to the file. UI-04 includes a 1 kHz ack storm.

**A16 — Dependencies (med).** Applied in the §7 graph: models move to Task 4, the fit core becomes Task 8b, camera persistence moves to Task 21, and Task 13 gets a fallback
fixture. J-02 and X-03 move to Task 9.

**A17 — Headless preview (med).** New `kerf/gcode/render.py` (Pillow; Qt-free) renders parsed moves to PNG for `kerf preview` and for
golden image tests. Added to Task 9.

**A18 — Single interval source; power semantics (med).** `dpi` is removed from `CutSettings`; `line_interval_mm` is the only source of truth, and the UI
shows the equivalent DPI. Grayscale: `p = min + (max − min)·(1 − v/255)`, and pixels with v = 255 are skipped (no burn). In line and fill modes, `power_min` is the
power at corners under M4. GRBL handles that dynamically, so the emitter uses `power_max` only and the UI disables `power_min` outside image mode. R-02 and R-04 amended.

**A19 — Fill rules (med).** The scanline grid is anchored to the global origin (`y = k·interval`), so adjacent shapes and passes line up. Crossings
use a half-open `[y0, y1)` rule. Overlapping shapes on the same layer are **unioned** (pyclipper) before scanning; holes come only from
explicit inner contours in a single shape or group. F-01 expects exactly the lines `k·interval` within `[0,10)` = 10 lines. F-02 is amended; new **F-05** covers a scanline through a vertex.

**A20 — Fit validity (med).** Reject only coincident points (distance < 0.5 mm). Umeyama with `det = +1` (no reflection). The similarity
scale bound is a parameter (default [0.9, 1.1]). For n = 2 the residual is reported. K-02 amended (collinear is valid).

**A21 — Camera alignment specifics (med).** Points are in **undistorted pixel** coordinates (`cv2.undistortPoints(..., P=K)`). At least 6 pairs
are needed; the residual is leave-one-out RMS. The `rotary` setup overlay is labelled approximate and is not used for registration clicks. If the lens resolution
differs from the frame resolution → `CalibrationError`. V-02 amended.

**A22 — Streamer accounting (low).** Byte cost = `len(line) + 1` (newline). Usable = `rx_buffer − 1`. Comments and blank lines are stripped
before streaming, and a `sent_index → source_line` map makes `GrblErrorEvent.line_index` refer to the G-code file line. S-02 amended.

**A23 — Transport timeouts (low).** `SerialTransport` uses `write_timeout=1 s`. Realtime bytes use a separate write path that never waits on the
line-write lock. If no banner arrives within 2.5 s of opening, it sends `\r\n` and then `$I`; a response means proceed. Tests **T-06** (write timeout),
**C-18** (no banner).

**A24 — Focus-scoped shortcuts (low).** Jog arrows and Space are active only when the Machine panel has focus or "jog mode" is toggled on (shown
in the status bar). Esc stops only when RUNNING or PAUSED, and the toolbar Stop button is always live. Test **UI-07**.

**A25 — Coverage gaps (low).** New cases: **C-19** set origin (`G10 L20 P1 X0 Y0`). This writes the persistent G54 to EEPROM, so it is limited to
explicit user actions. **C-20** go_to, **C-21** home success (`$22=1` fake). **UI-08** mirror/align/distribute/group. **UI-09** Bézier tool.
**W-02** interval test. **W-03** engrave-then-cut ordering. **M-10** CSV export. **L-07** `check|ports|presets|materials|machine` each
happy+error. **UI-10** recent files. **UI-11** unsaved-changes and running-job prompts on close. **UI-12** Preview window Play/Pause at 1x-100x (playhead follows the scrubber, stops at the end, a new job stops playback). Tiers fixed: UI-04 = perf, UI-06 = perf, PERF-01 = perf.

**A26 — Cross-platform goldens (low).** Coordinates are quantised to `10^-decimals` at the IR→emit boundary (`round` half-even), before
formatting. Dependencies are pinned exactly in `uv.lock`. Vector goldens are byte-identical across OSes. Raster goldens are byte-identical on the
reference OS (Linux x86-64) and compared move-by-move with a 1-pixel / 1-S-unit tolerance on others. E-06 amended.

**A27 — CLI grammar (owner directive, 2026-12-03).** Every command follows
`kerf [global options] <command> [command options] [arg ...]`. Options come before positional arguments, and each command has
one level. Library commands take their action as the first positional argument (`kerf materials --category wood list`).
- **Global options** (before `<command>`): `-h/--help`, `--version`, `-v/--verbose` (repeatable; `-vv` shows tracebacks),
  `-q/--quiet`, `--json` (machine-readable output on stdout), `--units mm|in` (display units and the default for unit-less
  length arguments), `--machine ID` (profile; default from prefs), `--port PORT|auto|fake://…`, `--no-color`.
- **Commands:**
  `gcode [-o FILE] [--origin MODE] [--anchor POS] [--offset X,Y] [--register POINTS.json] PROJECT` ·
  `preview [-o FILE] [--px-per-mm N] PROJECT` · `check PROJECT` · `ports` · `probe [-o FILE]` · `home` · `unlock` ·
  `frame [--confirm-safety] [--power PCT] PROJECT` · `run [--confirm-safety] [--origin MODE] [--anchor POS] PROJECT` ·
  `batch [--confirm-safety] [--resume] BATCHFILE` ·
  `testgrid [--powers MIN:MAX:STEP] [--speeds MIN:MAX:STEP] [--cell SIZE] [--gap SIZE] -o FILE` ·
  `materials [--category C] [--laser ID] [--overwrite] list | show ID | export FILE | import FILE` ·
  `presets list | show NAME | export FILE | import FILE` · `machines list | show ID | export ID FILE | import FILE`.
- **Values:** lengths accept unit strings (`10`, `10mm`, `0.5in`, `3/8in`) parsed by `parse_length` with `--units` as the default.
  Ranges are `MIN:MAX:STEP`. Points are `X,Y`. `--origin` is `absolute|user|current` and `--anchor` is `tl|tc|tr|ml|mc|mr|bl|bc|br`.
- **Exit codes:** 0 success · 1 runtime error (bad file, I/O, validation) · 2 usage error (argparse) · 3 safety refusal
  (missing `--confirm-safety`, or a preflight `block` issue) · 4 machine error (alarm, GRBL error, disconnect) · 130 interrupted
  (Ctrl-C after the safe-stop sequence). L-03 now expects exit **3**, not 2.
- **Output:** results go to stdout and diagnostics to stderr. An error is one line `kerf: error: …` with no traceback unless `-vv`. `--json` emits one
  JSON document per command. `--port` and `--machine` are global because every machine-facing command shares them.

**A28 — Headless job server (owner directive, 2026-12-04).** A long-running `kerf server run` lets other programs and machines (through an SSH
tunnel) submit and check jobs. Decisions: it listens **only** on a user-owned Unix socket and on loopback TCP; clients may submit, check, preview
and queue, but **a burn starts only after a local operator confirms** on the machine.
- **Listeners.** Unix socket `$XDG_RUNTIME_DIR/kerf/server.sock` (fallback: the data dir), directory 0700, socket 0600. TCP on `127.0.0.1`/`::1`
  only (default port 47823, `--port 0` disables). A non-loopback `--bind` is refused (exit 2). TCP clients must send `auth` first with the token
  from `<runtime>/kerf/server.token` (0600, random 32 bytes, rewritten each start, compared in constant time).
- **Protocol.** One JSON object per line, UTF-8, ≤ 16 MiB per line (projects travel base64 inside it). Request `{"id", "method", "params"}`;
  reply `{"id", "ok": true, "result"}` or `{"id", "ok": false, "error": {"code", "message"}}`. Error codes reuse the CLI exit meanings
  (`usage`, `runtime`, `safety`, `machine`). Methods: `auth`, `status`, `queue`, `submit {project_b64, name, options}`, `check {job}`,
  `preview {job, px_per_mm}`, `gcode {job}`, `cancel {job}`, `hold`, `stop`, and `confirm {job, safety: {eyewear, air_assist, fire_watch}}`.
- **Who may confirm.** `confirm` is accepted only on the Unix socket and only from a peer with the server's own uid (`SO_PEERCRED`;
  on platforms without it, `confirm` is refused). TCP clients get `safety` for `confirm`. `kerf server confirm JOB` on the machine sends it after asking the
  three safety questions on the terminal (`--yes` is not offered). The GUI can confirm the same way later. `stop` and `hold` are accepted from any
  authenticated client: stopping is always safe and goes through the A5 safe-stop sequence.
- **Running.** A confirmed job runs through `JobService.start` with the ack set from that confirmation (the only start path). Preflight `block`
  issues refuse it. One job runs at a time; the queue is FIFO and never auto-starts the next job. Every job needs its own confirm.
  A confirmation expires after 120 s if the machine is busy, and is cleared on any alarm or disconnect.
- **Limits.** ≤ 32 queued jobs, ≤ 64 MiB stored per job, ≤ 16 concurrent clients, 30 s idle timeout per connection, ≤ 8 unauthenticated
  connections. Submitted projects are parsed with the normal loaders (schema-validated); they are untrusted input.
- **State.** Queue in `<data>/server/queue/<job-id>/` (`project.kerf`, `job.json`), written atomically; on restart the queue loads and
  every confirmation is cleared. A job that was running when the server died is marked `interrupted`, never resumed automatically.
- **Shutdown.** SIGTERM/SIGINT: refuse new requests, safe-stop a running job (`!`, wait for Hold, `^X`), close the port, remove the socket and token.
- **Logs.** stderr (journald under systemd): requests with method and job id, never project contents or the token.
New cases: **SV-01** submit → queue → check → confirm → runs on FakeGrbl to Idle; **SV-02** TCP `confirm` refused (`safety`), no motion; a `confirm` from an SSH session (SSH environment, or an `sshd`/`dropbear`/`mosh-server`/`tmux`/`screen` ancestor; unknown process fails closed) refused, no motion (owner decision 2026-12-04);
**SV-03** TCP without/with wrong token refused, constant-time compare; **SV-04** non-loopback bind refused; **SV-05** socket and token file
modes 0600, dir 0700; **SV-06** oversized line, invalid JSON, unknown method, hostile project (path tricks, schema 2) → error reply,
server keeps running; **SV-07** queue limit and client limit; **SV-08** preflight block → `confirm` returns `safety`, no motion;
**SV-09** `stop` from TCP during a run → safe-stop sequence, laser off last; **SV-10** SIGTERM during a run → safe stop, socket and
token removed; **SV-11** restart with a queued and a confirmed job → both queued, confirmation cleared, running job marked `interrupted`;
**SV-12** client disconnect mid-run does not stop or orphan the job; status reflects progress.

**A29 — Linux installer and systemd user unit (owner directive, 2026-12-04).** `scripts/install.sh` (POSIX shell + bash, shellcheck-clean):
- **Modes.** Default per-user: `uv tool install` of the checkout (or `pipx` if uv is missing) into `~/.local`, desktop entry in
  `~/.local/share/applications/kerf.desktop`, the user unit in `~/.config/systemd/user/kerf-server.service`. `--prefix DIR` installs a
  venv under `DIR/lib/kerf` with wrappers in `DIR/bin` (root needed only if DIR needs it). `--no-service`, `--no-desktop`.
- **Serial access.** `--udev` (needs root, asks first) installs `60-kerf-laser.rules`: CH340 `1a86:7523` and CP210x `10c4:ea60` get
  `GROUP="dialout", MODE="0660"` and a `/dev/kerf-laser` symlink. Without it the script only prints the `usermod -aG dialout` hint.
- **The unit.** `systemctl --user` unit running `kerf server run`; `Restart=on-failure`; hardening: `NoNewPrivileges=yes`,
  `ProtectSystem=strict`, `ProtectHome=read-only` with `ReadWritePaths=%h/.config/kerf %h/.local/share/kerf %t/kerf`, `PrivateTmp=yes`,
  `RestrictAddressFamilies=AF_UNIX AF_INET AF_INET6`, `IPAddressAllow=localhost`, `IPAddressDeny=any`, `DevicePolicy=closed` with
  `DeviceAllow=char-ttyUSB rw` and `char-ttyACM rw`, `LockPersonality=yes`. `MemoryDenyWriteExecute` is not set, because some binary wheels need writable executable memory. The installer enables it only with `--enable-service`; it never starts the laser.
- **Behaviour.** Idempotent; `--dry-run` prints every action and changes nothing; `--uninstall` removes exactly what it installed (manifest in
  `~/.local/share/kerf/install-manifest.txt`) and leaves user data. No network fetches except the package install itself; no `curl | sh`.
New cases: **IN-01** `--dry-run` into a temp HOME changes nothing; **IN-02** install into a temp HOME/prefix creates the wrappers, desktop
entry, unit and manifest; `kerf --version` runs from the wrapper; **IN-03** re-run is idempotent; **IN-04** `--uninstall` removes exactly the
manifest, keeps user data; **IN-05** unit file passes `systemd-analyze verify` (skipped when unavailable) and contains the hardening keys;
**IN-06** shellcheck clean (skipped when unavailable); `--udev` without root refuses before writing.

**A30 — Virtual A5 dry-run simulator (owner directive, 2026-12-05).** `FakeGrbl` records each planned move with the laser power as a 0..1
fraction of `$30` (0 for rapids in laser mode, jogs and laser off; M3 and M4 both burn only while moving), keeps a capped trace
(`trace_since`, `head`, `motion_state`) and `set_time_scale` rescales the remaining time mid-job. Machine > "Connect Virtual A5 (simulator)"
connects the Machine dock to `fake://?time_scale=1&homing=0` and opens `SimulatorWindow`, which shows the bed, the honeycomb area, the head and
the burn marks live at 1x to 100x. Jobs go through `JobService` with preflight and the safety acknowledgement exactly as on hardware.
New cases: **SIM-01** burn vs rapid power in the trace (M3/M4/M5, S scaling); **SIM-02** `set_time_scale` mid-job; **SIM-03** trace cap keeps
indices monotonic; **SIM-04** window draws burn pixels, speed selector sets the time scale; **SIM-05** menu action connects, opens the window,
disconnect detaches; **SIM-06** a full job through `JobService` ends READY. `kerf simulate [--speed N | --instant] [--png FILE] [--px-per-mm N] PROJECT` (registry `job.simulate`, not a firing command) runs the same job path against a private simulator (`--port` must be absent or `fake://`, else exit 2) and reports lines, burn and travel length, max power and the exact job time at 1x (`FakeGrbl.motion_seconds`). New cases: **SIM-07** instant run, lengths and line count; **SIM-08** `--json` shape; **SIM-09** `--speed`/`--instant`/`--port` validation exits 2; **SIM-10** a blocking preflight issue exits 3 and sends nothing; **SIM-11** `--png` renders burns and rapids, bad parent or `--px-per-mm` exits 2; **SIM-12** a fast real-time run matches the planned estimate; **SIM-13** stats and speed helpers; **SIM-14** Ctrl+C stops the job and exits 130.
