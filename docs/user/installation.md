# Installation

!!! info "Status: partly available"
    You can clone the repository and run `uv sync` today (Task 1). The Linux install script is implemented (Task 27). Packaged installers for each operating system are **planned** (Task 24); until then you work from a source checkout.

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

## Install script (Linux)

`scripts/install.sh` installs Kerf from a source checkout. It needs `uv` (or `pipx`) for the default per-user install. It downloads nothing except the Python packages themselves.

```bash
scripts/install.sh --dry-run      # print every action, change nothing
scripts/install.sh                # per-user install
scripts/install.sh --prefix DIR   # venv in DIR/lib/kerf, wrappers in DIR/bin
```

| Flag | Effect |
|---|---|
| `--prefix DIR` | Install into a venv under `DIR/lib/kerf` with `kerf` and `kerf-gui` wrappers in `DIR/bin`. Root is needed only if `DIR` needs it. |
| `--no-service` | Do not install the systemd user unit. |
| `--no-desktop` | Do not install the desktop entry. |
| `--enable-service` | Also run `systemctl --user enable kerf-server.service`. It never starts the service. |
| `--udev` | Install the serial udev rule. Needs root and asks before writing; without root it refuses before writing anything. |
| `--dry-run` | Show what would happen and change nothing. |
| `--uninstall` | Remove exactly what the install manifest lists. |

The per-user install runs `uv tool install` (or `pipx install`), so `kerf` and `kerf-gui` land in `~/.local/bin`. Make sure that directory is on your `PATH`. The script is safe to run again.

**What it writes**

- the `kerf` and `kerf-gui` commands (`~/.local/bin`, or `DIR/bin` with `--prefix`)
- `~/.local/share/applications/kerf.desktop`
- `~/.config/systemd/user/kerf-server.service`
- `~/.local/share/kerf/install-manifest.txt`, the list of everything above
- the empty directories `~/.config/kerf` and `~/.local/share/kerf`, which the unit needs

The script honours `XDG_CONFIG_HOME` and `XDG_DATA_HOME`.

**Uninstall.** `scripts/install.sh --uninstall` removes only the files in the manifest. Your projects, settings and material library stay where they are.

**Serial access (udev).** Without `--udev` the script only prints the `usermod -aG dialout` hint. With `sudo scripts/install.sh --udev`, CH340 (`1a86:7523`) and CP210x (`10c4:ea60`) adapters get group `dialout`, mode `0660` and a `/dev/kerf-laser` symlink. Log out and in after adding yourself to the group.

**The server unit.** `kerf-server.service` runs `kerf server run` as a hardened user service (no new privileges, read-only home except Kerf's own directories, loopback networking only, serial devices only). It is installed but not enabled by default. Enable it with `--enable-service` or later:

```bash
systemctl --user enable kerf-server.service
systemctl --user start kerf-server.service
```

A user service stops when your last login session ends. To keep it running without a login session, run `loginctl enable-linger $USER` once.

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
