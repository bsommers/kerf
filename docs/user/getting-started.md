# Getting started

!!! info "Status: command line and GUI available (machine control and wizard tested on the simulator only)"
    The `kerf` commands work today (see [Command line](cli.md)). `uv run kerf-gui` opens the window with the bed and honeycomb outline, drawing and text tools, layers, properties, the material picker, the camera dock, the Machine dock (connect, jog, frame, hold-to-fire, run/pause/stop), the console and the start-job wizard. Nothing has been run on a real A5 yet.

## What you can run today

After [installation](installation.md):

| Command | Result |
|---|---|
| `uv run kerf --version` | Prints the version |
| `uv run kerf --help` | Prints the help text (no subcommands yet) |
| `scripts/verify.sh --quick` | Lint, types, smoke and unit tests |
| `scripts/verify.sh` | Every test tier except hardware-in-the-loop |

The read-only hardware probe (`scripts/probe_machine.py`, Task 2) is planned. See [Machine setup](machine-setup.md#reading-your-machine-the-probe).

## Planned: your first job

The milestones in the plan arrive in this order:

1. After Task 9, `kerf gcode` writes G-code from a project, so you could send it with another program.
2. After Task 15, `kerf run` burns from the command line.
3. After Task 18 (done), the desktop app is usable for flat-bed jobs.
4. Rotary and camera are available; registration and batch are still to come.

The workflow below is for the finished desktop app (`kerf-gui`).

```mermaid
flowchart LR
    A[Design or import] --> B[Assign layer settings]
    B --> C[Preview]
    C --> D[Connect]
    D --> E[Set work origin]
    E --> F[Start-job wizard]
    F --> G[Frame]
    G --> H[Run]
```

1. **Pick a machine profile.** Kerf will ship an ATOMSTACK A5 profile. See [Machine setup](machine-setup.md).
2. **Draw or import.** Use the shape tools, or import SVG, DXF, PNG, JPG or BMP. See [Designing](designing.md).
3. **Give each layer a mode and settings.** Choose `line`, `fill` or `image`, then speed and power. Start from a [recipe](materials-and-presets.md); seeded recipes are unverified starting points.
4. **Preview.** The preview is drawn from the exact G-code that will be sent, so what you see is what the machine receives. See [Concepts](concepts.md#preview-is-the-emitted-g-code).
5. **Connect.** Choose the port and connect. See [Running jobs](running-jobs.md#connect).
6. **Jog and set the work origin** on the material.
7. **Start the wizard** (Ctrl+Enter). It walks through safety acknowledgement, focus, air assist, the preflight list and framing, and then starts.
8. **Stay at the machine.** You can pause (Space) or stop (Esc) at any time. See [Safety](safety.md).

!!! warning
    Use scrap material for your first runs on a new setup, with eye protection on. See [Safety](safety.md).
