# Data formats

!!! info "Status: implemented (data-model.md, plan §5.7-5.8, §10 A2/A4/A18)"
    Done: Task 4 (document, project zip, atomic writes), Task 13 (config, profiles, presets) and Task 14 (material DB). This page summarises; [data-model.md](../specs/001-kerf-laser-app/data-model.md) is the schema authority.

## Common rules

- Every persisted file carries `schema_version: int`. Loaders call `migrate(raw)` before validating; an unknown future version raises `SchemaVersionError` and is never guessed at (D-04, M-09).
- Writes are atomic: temp file in the same directory, `fsync`, `os.replace` (§5.8). A crash never leaves a half-written file (D-06). The helper is `atomic_write(path, bytes)` in `kerf.core.atomic`.
- Models are pydantic v2. Everything is in mm; inches exist only in `units.py`, widgets and CLI argument parsing.

## Locations (`platformdirs`, appname `kerf`)

| What | Location | Model |
|---|---|---|
| Preferences | `user_config_dir/prefs.json` | `AppPrefs` |
| Machine profiles | `user_config_dir/machines/<id>.json` plus bundled read-only `kerf/data/machines/*.json` | `MachineProfile` |
| Layer presets | `user_config_dir/presets.json` | `PresetLibrary` |
| Material DB | `user_data_dir/materials.sqlite` (seeded from `kerf/data/materials_seed.json`) | SQLite |
| Camera calibrations | `user_config_dir/cameras/<camera_key>.json` | `CameraCalibration` |
| Autosave | `user_data_dir/autosave/<key>.kerf` + `<key>.json` (key = hash of the source path, or `untitled`) | project |
| GRBL settings backups | `user_data_dir/grbl_backups/<machine>-<ISO8601>.json` | `{n: value}` |
| Logs | `user_log_dir/kerf.log` (rotating, 5 x 2 MB) | text |

## Project file `.kerf`

A zip containing `project.json` (`Document`, `schema_version` 1) and `assets/<sha256>.png|jpg` (content-addressed raster images).

Load rules (§5.7, D-05):

- Member names must match `^(project\.json|assets/[0-9a-f]{64}\.(png|jpg))$`; anything else raises `ProjectLoadError`.
- Total uncompressed size at most 512 MiB; each image at most 100 MP. Sizes are validated before allocation.
- Path traversal, absolute paths, symlink entries, extra members and zip bombs are rejected with nothing written outside.
- Saving is idempotent: fixed zip timestamps (1980-01-01) and sorted members give identical bytes on repeated saves (D-02).

`Document` holds `shapes` (z-order = list order; kinds `rect`, `ellipse`, `polygon`, `path`, `text`, `image`, discriminated by `kind`), `layers` (output order = list order), `JobSettings`, optional `RotarySettings`. Text shapes store the resolved outline (D5). `CutSettings` has no `dpi` field (A18): `line_interval_mm` is the single source of truth and the UI shows 25.4 / interval.

`JobSettings.registration` is the document-to-work affine (A4) and `registration_wco` records the WCO at capture; a mismatch blocks with `REGISTRATION_STALE`.

## Machine profile, prefs, presets

- `MachineProfile` (bundled `atomstack-a5.json`: 400x410 bed, origin `front_left`, `s_max` 1000, baud 115200, `has_homing=false`, `air="manual"`, honeycomb fixture 380x284x22, rotary `r3` placeholders with `verified=false`). A user copy overrides the bundled one by id; bundled files are read-only (M-02). A2 adds `setup_profiles: dict[str, SetupProfile(fixture_id, camera_alignment)]`; `verified: dict[str, bool]` flags measured-on-hardware fields.
- `AppPrefs`: display unit, active machine, last port, jog steps and feed, at most 10 recent files, autosave interval, `camera_key`, `setup_profile` (default `flat`).
- `PresetLibrary`: `LayerPreset(name, mode, settings)`; names unique per mode (M-04).

## Material database

SQLite with `PRAGMA user_version = 1`, WAL, foreign keys on. Tables `material(name, category, thickness_mm, notes; UNIQUE(name, thickness_mm))` and `recipe(material_id, laser_profile, operation in cut|score|fill|image, settings_json, verified, source, notes, timestamps; UNIQUE(material_id, laser_profile, operation))` with cascade delete. `settings_json` is validated on read and write. Every seeded recipe has `verified=0` and `source='seed: starting point - run a test grid'`. A future `user_version` refuses to open and never modifies the file (M-09); a corrupt or locked DB gives a typed error and the app runs with the library disabled (M-08). Export/import is JSON plus a flattened CSV; conflicts keep the existing row unless `--overwrite`.

## Camera calibration

`CameraCalibration(camera_key, lens: LensCalibration | None, alignments: dict[str, BedAlignment])`, stored per camera key `"<backend>:<index>:<name>"`. `LensCalibration` holds image size, `K`, `dist`, `rms_px`. `BedAlignment` holds `setup_profile`, the 3x3 homography `H` (undistorted pixels to bed mm), `residual_mm`, `created_at`. See [Vision and registration](vision-and-registration.md).

## Batch file and state

`<name>.kerfbatch.toml` (read with `tomllib`, written with `tomli-w`): `schema_version`, `machine`, `port` (`auto` or explicit), and `[[job]]` entries with `project` (relative to the batch file's directory; must stay inside it), `copies`, optional `origin_mode`, optional operator `prompt`.

State file `<batch>.state.json`: `{"schema_version":1,"batch_sha256":...,"completed":[[job_idx, copy_idx],...],"failed":{...}}`. Resume is allowed only if `batch_sha256` matches. Resume always restarts at a copy boundary, never mid-burn (B-02, B-04). In `current_position` mode, `BatchRunner` snapshots WPos once per batch job and returns to it before each later copy (A9).

!!! note "Spec wording"
    spec.md says the batch resumes "at a job boundary"; data-model.md and the plan say copy boundary. This page follows data-model.md and the plan.
