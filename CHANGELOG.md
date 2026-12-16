# Changelog

All notable changes to Kerf are listed here. Versions follow [Semantic Versioning](https://semver.org/).

## Unreleased

### Added
- `kerf simulate`: the command-line Virtual A5. Dry-runs a project through the real job path (plan, preflight, G-code, streaming) on the built-in simulator with no hardware; reports lines, burn and travel length, max power and machine time (`--speed N` or `--instant`, `--json`), and `--png FILE` draws what ran.

### Fixed
- `kerf run`: a Ctrl-C can no longer be lost. The interrupt is also recorded, so the job is stopped (or not started) even if Python discards the exception.
- `kerf batch`: the same fix; after a Ctrl-C no further copy is asked about, moved to or burned.

## 0.1.0 (2026-12-06), pre-release

First public pre-release. **Not yet tested on a real laser:** everything below has been verified against Kerf's built-in GRBL simulator only. Hardware-in-the-loop testing on the ATOMSTACK A5 comes before 1.0. Do not leave a running laser unattended, and wear eyewear rated for your laser.

### Added

- **Desktop app (`kerf-gui`):** true-scale bed and fixture canvas in mm or inches; drawing and text tools; layers and properties; material picker; undo/redo; File > Open Recent; autosave with crash recovery; a prompt to save unsaved edits on close.
- **Import:** SVG, DXF and images (raster with dithering).
- **Operations:** line (cut/score), fill (scanline engrave) and image layers with passes, kerf offset and air assist; test grid and interval test; engrave-then-cut ordering.
- **Machine control:** Machine dock (connect, jog, home/unlock, origin, go to, frame, low-power fire), console, start-job wizard with safety acknowledgement and preflight, pause/resume/stop.
- **Preview:** drawn from the G-code Kerf will send, with a time scrubber and Play at 1x to 100x.
- **Virtual A5:** Machine > Connect Virtual A5 dry-runs a job through the real streaming path and shows the head and burn marks live at 1x to 100x.
- **Camera:** lens calibration, bed alignment and overlay; point-based registration.
- **Rotary:** ATOMSTACK R3 setup with a calibration wizard.
- **Library:** machine profiles (ATOMSTACK A5), layer presets and a material database.
- **Batch:** queued projects with copies and operator prompts, resumable at copy boundaries; the Batch window and `kerf batch` share one runner.
- **Command line (`kerf`):** run, frame, home, unlock, check, preview, gcode export, batch, test grids and the material, preset and machine libraries, with `--json` output.
- **Headless job server (`kerf server`):** submit, check, preview and queue jobs remotely; a burn starts only after a confirm at the machine.
- **Installers** and user and developer documentation at https://bsommers.github.io/kerf/.

### Known limitations

- No hardware testing yet (plan Tasks 2 and 25).
- UI responsiveness (UI-04) is enforced on Linux only; Windows and macOS still need measurement on real PCs.
- No standalone app bundle is published with this release; install from the wheel or source.
