# Command line

!!! info "Status: planned (Task 15)"
    Today `kerf --help` and `kerf --version` work and **no subcommand exists yet**. Everything below is the planned command set from the design. `kerf gcode` is expected first (after Task 9) and `kerf run` after Task 15. Option spellings may change before release.

The command line shares one planner and emitter with the desktop app, so the same project gives the same G-code.

## Laser safety flag

Any command that can fire the laser requires `--confirm-safety`. Without it the command prints a message, exits with status 2 and sends nothing. The flag asserts that you are at the machine, wearing proper eye protection, with the material and focus ready. See [Safety](safety.md).

Errors such as a bad project path, an invalid unit or an unknown machine id print one line and exit with status 1, without a traceback.

## Commands

| Command | Purpose | Fires laser |
|---|---|---|
| `kerf gcode P.kerf -o out.nc [--origin ...]` | Write G-code for a project | no |
| `kerf preview P.kerf -o out.png` | Render a preview PNG | no |
| `kerf check P.kerf [--machine id]` | Offline preflight checks | no |
| `kerf ports` | List serial ports | no |
| `kerf machine probe --port P -o file.json` | Read machine info and a `$$` snapshot | no |
| `kerf machine home --port P` | Home (`$H`) | no |
| `kerf machine unlock --port P` | Unlock (`$X`) | no |
| `kerf machine list` / `show` / `export` / `import` | Manage machine profiles | no |
| `kerf frame P.kerf --port P --confirm-safety` | Frame the job | only if the profile's frame power is above 0 |
| `kerf run P.kerf --port P --confirm-safety [--origin ...]` | Run a job | yes |
| `kerf batch B.kerfbatch.toml --confirm-safety [--resume]` | Run a [batch](batch.md) | yes |
| `kerf materials list` / `show` / `export` / `import` | Material library | no |
| `kerf presets list` / `export` / `import` | Layer presets | no |
| `kerf testgrid --powers 10:100:10 --speeds ... -o grid.kerf` | Generate a [test grid](materials-and-presets.md#test-grid) project | no |
| `kerf gcode ... --register points.json` | Apply [registration](camera-and-registration.md#from-the-command-line) | no |

The plan does not specify the arguments of `list`, `show`, `export` and `import` in detail, except that a materials import has `--overwrite` to replace existing rows. It also mentions an `--origin-offset` option in a test case, with unit strings such as `1in`. It does not otherwise define the `--origin` argument syntax.

## Things the command line deliberately does not do

- **Jog** and **fire pointer**: GUI only, so a laser is never fired from a script.
- **Rotary calibration** and **camera calibration**: interactive, GUI only.
- Creating or editing projects: the command line takes finished `.kerf` files as input.

## Ports and the simulator

`--port` takes a serial device (for example `/dev/ttyUSB0` or `COM3`). The simulated controller is `--port fake://`, which is the planned way to try a run with no hardware:

```bash
uv run kerf run tests/golden/rect_cut.kerf --port fake:// --confirm-safety
```

Pressing Ctrl+C during `kerf run` performs a safe stop.

## Exit codes

| Code | Meaning |
|---|---|
| 0 | Success |
| 1 | Error, for example a bad input |
| 2 | `--confirm-safety` missing on a command that fires the laser |

The spec defines no other exit codes.
