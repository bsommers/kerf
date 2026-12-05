# Data model — Spec 001

Every persisted file carries `schema_version: int`. Loaders call `migrate(raw) -> current` before validating.
An unknown **future** version raises `SchemaVersionError`; the loader never guesses. Writes are atomic: write to a temporary file in the same directory,
`fsync`, then `os.replace`.

## Storage locations (`platformdirs`, appname `kerf`)

| What | Location | Format |
|---|---|---|
| App preferences | `user_config_dir/prefs.json` | `AppPrefs` |
| Machine profiles | `user_config_dir/machines/<id>.json` (+ bundled read-only `kerf/data/machines/*.json`) | `MachineProfile` |
| Layer presets | `user_config_dir/presets.json` | `PresetLibrary` |
| Material DB | `user_data_dir/materials.sqlite` (seeded from `kerf/data/materials_seed.json` on first run) | SQLite |
| Camera calibrations | `user_config_dir/cameras/<camera_key>.json` | `CameraCalibration` |
| Autosave | `user_data_dir/autosave/<key>.kerf` + `<key>.json` (key = hash of the source path, or `untitled`) | project |
| GRBL settings backups | `user_data_dir/grbl_backups/<machine>-<ISO8601>.json` | `{n: value}` |
| Logs | `user_log_dir/kerf.log` (rotating, 5 × 2 MB) | text |

## Project file `.kerf` (zip)

```
project.json          # Document, schema_version 1
assets/<sha256>.png   # raster images, content-addressed
```

Zip rules: only these member names are allowed (regex `^(project\.json|assets/[0-9a-f]{64}\.(png|jpg))$`). Total
uncompressed size ≤ 512 MiB. Each image ≤ 100 MP. Anything else → `ProjectLoadError`.

```python
class Document(BaseModel):
    schema_version: Literal[1] = 1
    id: UUID
    name: str
    shapes: list[Shape]                  # z-order = list order
    layers: list[Layer]                  # output order = list order
    job: JobSettings
    rotary: RotarySettings | None = None
    created_at: datetime; modified_at: datetime

Affine = tuple[float, float, float, float, float, float]   # (a, b, c, d, e, f): x' = a·x + c·y + e ; y' = b·x + d·y + f

class ShapeBase(BaseModel):
    id: UUID; layer_id: str; transform: Affine = IDENTITY; locked: bool = False; group_id: UUID | None = None

class RectShape(ShapeBase):    kind: Literal["rect"];    w: PosMM; h: PosMM; corner_radius: NonNegMM = 0
class EllipseShape(ShapeBase): kind: Literal["ellipse"]; rx: PosMM; ry: PosMM
class PolygonShape(ShapeBase): kind: Literal["polygon"]; sides: int (3..64); radius: PosMM; star_inner_ratio: float | None (0<r<1)
class PathShape(ShapeBase):    kind: Literal["path"];    d: str            # SVG path data, mm, validated on load
class TextShape(ShapeBase):    kind: Literal["text"];    text: str; font_family: str; font_style: str; size_mm: PosMM;
                               align: Literal["left","center","right"]; outline_d: str   # resolved outline (D5)
class ImageShape(ShapeBase):   kind: Literal["image"];   asset: Sha256Hex; w_mm: PosMM; h_mm: PosMM
Shape = Annotated[Union[...], Field(discriminator="kind")]

class CutSettings(BaseModel):
    speed_mm_min: float  (1..60000)
    power_max_pct: float (0..100); power_min_pct: float (0..power_max_pct)
    passes: int (1..100)
    air_assist: bool = False
    laser_on: Literal["M4","M3"] = "M4"        # D3
    kerf_offset_mm: float = 0  (-5..5; + = outward)       # line mode
    line_interval_mm: float = 0.1 (0.01..5)              # fill/image
    angle_deg: float = 0 (0..<180); bidirectional: bool = True; overscan_mm: float = 2.5 (0..50)
    dither: Literal["threshold","floyd_steinberg","jarvis","grayscale"] = "floyd_steinberg"
    negative: bool = False   # (A18: no dpi field; UI shows 25.4/line_interval_mm); threshold: int = 128 (0..255)

class Layer(BaseModel):
    id: str; name: str; color: str (#rrggbb); mode: Literal["line","fill","image"]; output: bool = True
    settings: CutSettings; material_recipe_id: int | None = None   # provenance only; settings are the source of truth

class JobSettings(BaseModel):
    origin_mode: Literal["absolute","user_origin","current_position"] = "absolute"
    anchor: Literal["tl","tc","tr","ml","mc","mr","bl","bc","br"] = "bl"    # used by user_origin/current_position
    registration: Affine | None = None   # D7; doc → work coords, replaces anchor (A4)
    registration_wco: tuple[float, float] | None = None   # WCO at capture; mismatch → REGISTRATION_STALE
    optimize_order: bool = True; inner_first: bool = True

class RotarySettings(BaseModel):
    enabled: bool; kind: Literal["roller"] = "roller"; axis: Literal["Y"] = "Y"
    steps_per_rev: PosFloat; roller_diameter_mm: PosMM; object_diameter_mm: PosMM
    y_scale: PosFloat           # computed per D6 then calibrated; persisted
    y_invert: bool = False      # A10
    calibrated: bool = False
```

## Machine profile

```python
class MachineProfile(BaseModel):
    schema_version: Literal[1] = 1
    id: str; name: str; vendor: str; model: str
    bed_w_mm: PosMM; bed_h_mm: PosMM; display_unit_hint: Literal["mm","in"] = "mm"
    origin: Literal["front_left","rear_left","front_right","rear_right"] = "front_left"
    s_max: int = 1000; baud: int = 115200; rx_buffer: int = 128; streaming: Literal["char_count","ping_pong"] = "char_count"
    has_homing: bool = False; laser_optical_w: float | None
    fire_max_pct: float = 1.0 (0..5); fire_max_s: float = 10 (0.1..30)    # pointer safety caps
    frame_power_pct: float = 0.0 (0..2)                                  # 0 = laser off while framing
    air: Literal["manual","M7","M8"] = "manual"
    fixtures: list[Fixture]; rotaries: list[RotaryHardware]
    setup_profiles: dict[str, SetupProfile]   # A2: {'flat': (None,'flat'), 'honeycomb': ('honeycomb-380x284','honeycomb'), 'rotary': (None,'rotary')}
    probed: dict[int, str] | None   # last $$ snapshot (read-only info)
    verified: dict[str, bool]       # per-field "measured on hardware" flags

class SetupProfile(BaseModel): fixture_id: str | None; camera_alignment: str
class Fixture(BaseModel):      id: str; name: str; w_mm; h_mm; x_mm; y_mm; height_mm   # honeycomb: 380×284×22
class RotaryHardware(BaseModel): id: str; name: str; kind: Literal["roller"]; steps_per_rev; roller_diameter_mm; needs_columns: bool
```

The bundled `atomstack-a5.json` has a 400×410 bed, origin front_left, s_max 1000, baud 115200, `has_homing: false`, optical power 5.5 W,
fixture `honeycomb-380x284`, rotary `r3` (placeholder steps and diameter, `verified=false`), and `air: "manual"`.

## App preferences

```python
class AppPrefs(BaseModel):
    schema_version: Literal[1] = 1
    display_unit: Literal["mm","in"] = "mm"; active_machine: str = "atomstack-a5"; last_port: str | None
    jog_steps_mm: list[float] = [0.1, 1, 10, 50]; jog_feed_mm_min: float = 3000
    recent_files: list[str] (≤10); autosave_s: int = 120; camera_key: str | None; setup_profile: str = "flat"
```

## Presets

```python
class LayerPreset(BaseModel):
    name: str
    mode: Literal["line", "fill", "image"]
    settings: CutSettings


class PresetLibrary(BaseModel):
    schema_version: Literal[1] = 1
    presets: list[LayerPreset]  # names unique per mode
```

## Material DB (SQLite, `PRAGMA user_version = 1`, WAL, foreign keys on)

```sql
CREATE TABLE material (
  id INTEGER PRIMARY KEY, name TEXT NOT NULL, category TEXT NOT NULL,       -- wood, acrylic, leather, paper, metal-coated, …
  thickness_mm REAL NOT NULL CHECK (thickness_mm >= 0), notes TEXT DEFAULT '',
  UNIQUE (name, thickness_mm));
CREATE TABLE recipe (
  id INTEGER PRIMARY KEY, material_id INTEGER NOT NULL REFERENCES material(id) ON DELETE CASCADE,
  laser_profile TEXT NOT NULL,                                -- e.g. 'atomstack-a5' (5.5 W)
  operation TEXT NOT NULL CHECK (operation IN ('cut','score','fill','image')),
  settings_json TEXT NOT NULL,                                -- CutSettings JSON (validated on read & write)
  verified INTEGER NOT NULL DEFAULT 0,                        -- 0 = seeded/unverified starting point
  source TEXT NOT NULL DEFAULT 'user', notes TEXT DEFAULT '',
  created_at TEXT NOT NULL, updated_at TEXT NOT NULL,
  UNIQUE (material_id, laser_profile, operation));
```

Export and import use JSON (`{"schema_version":1,"materials":[{…,"recipes":[…]}]}`) plus a CSV of flattened rows.
On import, a conflict defaults to keeping the existing row; `--overwrite` replaces it.

## Camera calibration

```python
class LensCalibration(BaseModel): image_w: int; image_h: int; K: list[list[float]] (3×3); dist: list[float]; rms_px: float
class BedAlignment(BaseModel): setup_profile: str; H: list[list[float]] (3×3, undistorted px → bed mm); residual_mm: float; created_at
class CameraCalibration(BaseModel): schema_version: Literal[1] = 1; camera_key: str; lens: LensCalibration | None; alignments: dict[str, BedAlignment]
```

`camera_key` is `"<backend>:<index>:<name>"`. Device names are unreliable across OSes, so the user confirms the camera on first use.

## Batch file (`.kerfbatch.toml`) and state

```toml
schema_version = 1
machine = "atomstack-a5"       # profile id
port = "auto"                  # or explicit
[[job]]
project = "coasters.kerf"      # relative to the batch file's directory; must stay inside it
copies = 4
origin_mode = "user_origin"    # optional override
prompt = "Load blank coaster, then press Continue"   # operator pause before each copy; omit = no pause
```

State file: `<batch>.state.json` = `{"schema_version":1,"batch_sha256":…,"completed":[[job_idx, copy_idx],…],"failed":{…}}`.
Resume is allowed only if `batch_sha256` matches the batch file. **Resuming always restarts at a copy boundary, never in the middle of a burn.**
