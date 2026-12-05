# Roadmap

!!! info "Status: Tasks 1, 3-22, 8b, 26 and 27 done; Task 2 needs hardware; Tasks 23-25 planned"
    Source: plan §7 and the amended dependency graph (A16). Task 8b is numbered after 8 but is a prerequisite of Task 8 (A16).

## Tasks

| # | Task | Depends on | Status |
|---|---|---|---|
| 1 | Scaffold, tooling, verification gate, guards | - | done |
| 2 | Read-only hardware probe tool (`scripts/probe_machine.py`) | 1 | planned |
| 3 | Units and geometry (`kerf/core/{units,geometry,errors}`) | 1 | done |
| 4 | Document model, assets, project file (owns `MachineProfile`, `Fixture`, `RotarySettings` models) | 3 | done |
| 5 | Shapes to polylines; line planner with kerf offset | 4 | done |
| 6 | Fill planner | 5 | done |
| 7 | Raster planner (`RasterRows`) | 5 | done |
| 8b | `registration/fit.py` core (K-01 to K-03) | 3 | done |
| 8 | Job planner, transforms, estimate, rotary | 6, 7, 8b, 10 | done |
| 9 | G-code emitter, parser, preflight, goldens | 8 | done |
| 10 | GRBL protocol parser and tables | 3 | done |
| 11 | Transports and FakeGrbl | 10 | done |
| 12 | Streamer and Controller | 11 | done |
| 13 | Config, machine profiles, presets | 4 | done |
| 14 | Material database | 4 | done |
| 15 | App services, command registry, CLI, batch | 9, 12, 13, 14 | done |
| 16 | GUI shell and canvas | 15 | done |
| 17 | GUI tools, properties, layers, presets, material picker | 16 | done |
| 18 | GUI machine control, preview, start-job wizard | 17 | done |
| 19 | Importers (SVG, DXF, image) | 4, 5 | done |
| 20 | Rotary (R3) end to end | 18, 8 | done |
| 21 | Camera | 16, 13 | done |
| 22 | Registration (GUI dialog) | 18, 21 | done |
| 23 | Batch window and workflow polish | 15, 18 | planned |
| 24 | Packaging and CI on 3 OSes | 23 | done (first 3-OS CI run pending) |
| 25 | Hardware-in-the-loop acceptance (owner, real A5) | 24 | planned |
| 26 | Headless job server (`kerf server`, A28) | 15 | done |
| 27 | Linux installer and systemd user unit (A29) | 26 | done |

## Dependency graph

```mermaid
flowchart LR
    T1[1 scaffold] --> T2[2 probe]
    T1 --> T3[3 units/geometry]
    T3 --> T4[4 document/project]
    T3 --> T10[10 protocol]
    T3 --> T8b[8b fit core]
    T4 --> T5[5 line planner]
    T4 --> T13[13 config]
    T4 --> T14[14 materials]
    T5 --> T6[6 fill]
    T5 --> T7[7 raster]
    T5 --> T19[19 importers]
    T4 --> T19
    T6 --> T8[8 job planner]
    T7 --> T8
    T8b --> T8
    T10 --> T8
    T8 --> T9[9 emitter/preflight]
    T10 --> T11[11 transports/fake]
    T11 --> T12[12 streamer/controller]
    T9 --> T15[15 services/CLI]
    T12 --> T15
    T13 --> T15
    T14 --> T15
    T15 --> T16[16 GUI canvas]
    T16 --> T17[17 GUI tools]
    T17 --> T18[18 machine control]
    T18 --> T20[20 rotary]
    T8 --> T20
    T16 --> T21[21 camera]
    T13 --> T21
    T18 --> T22[22 registration]
    T21 --> T22
    T15 --> T23[23 batch window]
    T18 --> T23
    T23 --> T24[24 packaging/CI]
    T24 --> T25[25 HIL]
    T15 --> T26[26 job server]
    T26 --> T27[27 installer]
```

## Notes

- The graph follows the A16 text: 1 to {2, 3}; 3 to {4, 10}; 4 to {5, 13, 14}; 3 to 8b; 5 to {6, 7, 19}; {6, 7, 8b, 10} to 8 to 9; 10 to 11 to 12; {9, 12, 13, 14} to 15 to 16 to 17 to 18; {18, 8} to 20; {16, 13} to 21; {18, 21} to 22; {15, 18} to 23; 23 to 24 to 25. Edges 3 to 8b and 3 to 10 are drawn from Task 3; Task 19 also needs Task 4 per §7.
- Task 13 uses `tests/fixtures/a5-probe.sample.json` until the owner's Task 2 probe lands, so it never blocks on hardware.
- The Task 1 body says mypy strict "for `kerf/{core,plan,gcode,grbl,registration,vision}`"; `pyproject.toml` applies strict to the whole `kerf` package.

## Milestones visible to the owner

After Task 9, `kerf gcode` works. After Task 15, `kerf run` burns from the CLI. After Task 18 the GUI is usable for flat-bed jobs (tested on the simulator, not yet on a real A5). Tasks 20-23 add rotary, camera, registration and batch.
