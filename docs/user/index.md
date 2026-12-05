# Kerf user guide

!!! info "Status: early development"
    Kerf is a GRBL laser engraving and cutting application tuned first for the ATOMSTACK A5 with the R3 rotary. Today the core library and the `kerf` command line exist (planning, G-code export, preview, import, machine control and batch against the simulator). There is no GUI yet, and nothing has been tested on a real A5. Everything else in this guide describes the **planned design** taken from the project specification, and is not usable yet. Each page opens with a status box that says which parts exist.

| Page | What it covers |
|---|---|
| [Installation](installation.md) | Requirements, `uv sync`, serial permissions per OS |
| [Getting started](getting-started.md) | What runs today, and the planned first-job workflow |
| [Concepts](concepts.md) | Units, bed and origin, layers, passes, power model |
| [Machine setup](machine-setup.md) | Machine profiles, the A5, accessories, unverified values |
| [Designing](designing.md) | Canvas, shapes, text, import, layer settings |
| [Running jobs](running-jobs.md) | Connect, jog, frame, start-job wizard, preflight |
| [Camera and registration](camera-and-registration.md) | Overlay, bed alignment, point registration |
| [Rotary](rotary.md) | R3 roller setup and calibration |
| [Materials and presets](materials-and-presets.md) | Recipes, presets, test grid |
| [Batch](batch.md) | Batch files, prompts, resume |
| [Job server](server.md) | `kerf server`: queue jobs from other programs; a burn needs a confirm at the machine |
| [Command line](cli.md) | Planned `kerf` commands |
| [Safety](safety.md) | Eye protection, fire, what the software does and does not do |
| [Troubleshooting](troubleshooting.md) | GRBL alarms and errors, serial problems, preflight messages |

Read [Safety](safety.md) before you fire a laser with any software.
