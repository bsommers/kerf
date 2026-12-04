# Installation

!!! info "Status: partly available"
    You can clone the repository and run `uv sync` today (Task 1). Packaged installers for each operating system are **planned** (Task 24); until then you work from a source checkout.

## Requirements

| Item | Requirement |
|---|---|
| Python | 3.12 |
| Package manager | [uv](https://docs.astral.sh/uv/) |
| Operating system | Linux, Windows or macOS |
| Laser | A GRBL 1.1 controller reached over USB serial (the A5 is the first target) |
| Camera (optional) | A USB camera, only for the planned camera features |

Kerf makes no network connections at runtime. It has no telemetry and no update check.

## Install from source (available today)

```bash
git clone <repository-url> laser-cutter
cd laser-cutter
uv sync
```

`uv sync` creates a `.venv` inside the repository and installs the pinned dependencies. Check that it worked:

```bash
uv run kerf --version
uv run kerf --help
scripts/verify.sh --quick
```

`scripts/verify.sh --quick` runs lint, type checks, and the smoke and unit tests. `scripts/verify.sh` with no flag runs every tier except hardware-in-the-loop.

!!! note
    Subcommands do not exist yet. `kerf --help` lists none, and `kerf` with no arguments prints the help text.

## Serial access

Kerf talks to the laser through a serial port. Set this up once per computer.

=== "Linux"

    Add yourself to the `dialout` group, then log out and back in:

    ```bash
    sudo usermod -aG dialout $USER
    ```

    Many hobby lasers appear as `/dev/ttyUSB0`.

=== "Windows"

    Many diode-laser controllers use a CH340 USB-serial chip. If the board does not appear as a COM port in Device Manager, install the CH340 driver from the chip vendor, then reconnect the USB cable.

=== "macOS"

    The camera features will need camera permission. macOS asks the first time Kerf opens a camera. If you dismissed the prompt, allow it under System Settings, Privacy and Security, Camera.

Kerf will rank CH340 and CP210x ports first in its port list (planned, Task 18).

## Packaged builds (planned)

Task 24 plans a PyInstaller build per operating system, produced by CI on tagged releases. The install notes for it will live in this guide once the builds exist.

Next: [Getting started](getting-started.md).
