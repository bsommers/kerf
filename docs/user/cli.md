# Command line

!!! info "Status: available (Task 15; `simulate` added later)"
    Every command below is implemented. Machine commands are tested against the built-in simulator (`--port fake://`)
    but **not yet on a real A5** (Task 25). Settings and data live in your user config and data folders; set
    `KERF_CONFIG_DIR` and `KERF_DATA_DIR` to use other folders. The grammar is fixed by plan amendment [A27](../specs/001-kerf-laser-app/plan.md#10-review-amendments-binding).

## Grammar

```text
kerf [global options] <command> [command options] [arg ...]
```

Options always come before positional arguments. Commands are one level deep. Library commands (`materials`, `presets`,
`machines`) take their action as the first argument.

## Global options

| Option | Meaning |
|---|---|
| `-h`, `--help` | Show help (also after a command: `kerf gcode --help`) |
| `--version` | Print the version |
| `-v`, `--verbose` | More detail; `-vv` also shows tracebacks |
| `-q`, `--quiet` | Errors only |
| `--json` | Machine-readable JSON on stdout |
| `--units mm\|in` | Display units, and the default unit for lengths given without one |
| `--machine ID` | Machine profile (default: the active profile in preferences) |
| `--port PORT\|auto\|fake://…` | Serial port; `auto` picks the most likely USB serial device; `fake://` uses the built-in simulator |
| `--no-color` | Plain output |

## Commands

| Command | Purpose | Fires the laser |
|---|---|---|
| `gcode [-o FILE] [--origin MODE] [--anchor POS] [--offset X,Y] [--register POINTS.json] PROJECT` | Write G-code | no |
| `preview [-o FILE] [--px-per-mm N] PROJECT` | Render the toolpath preview to PNG | no |
| `check PROJECT` | Plan the job and run preflight offline | no |
| `ports` | List serial ports | no |
| `probe [-o FILE]` | Read-only machine info (`$I`, `$$`, `$G`); planned in Task 2 as a script | no |
| `home`, `unlock` | `$H` / `$X` | no |
| `frame [--confirm-safety] [--power PCT] PROJECT` | Trace the job outline | only if `--power` > 0 |
| `run [--confirm-safety] [--origin MODE] [--anchor POS] PROJECT` | Run a job | yes |
| `simulate [--speed N \| --instant] [--png FILE] [--px-per-mm N] [--origin MODE] [--anchor POS] PROJECT` | Dry-run a project on the built-in simulator ([details](#simulate)) | no |
| `batch [--confirm-safety] [--resume] BATCHFILE` | Run a batch ([Batch jobs](batch.md)) | yes |
| `testgrid [--powers MIN:MAX:STEP] [--speeds MIN:MAX:STEP] [--cell SIZE] [--gap SIZE] -o FILE` | Generate a material test grid project | no |
| `materials [--category C] [--laser ID] [--overwrite] list \| show ID \| export FILE \| import FILE` | Material library | no |
| `presets list \| show NAME \| export FILE \| import FILE` | Layer presets | no |
| `machines list \| show ID \| export ID FILE \| import FILE` | Machine profiles | no |
| `server [--bind ADDR] [--tcp-port N] [--tcp] [--token-file FILE] [--name NAME] run \| status \| queue \| submit PROJECT \| check JOB \| cancel JOB \| confirm JOB \| stop` | Headless job server ([Job server](server.md)) | only after `confirm` at the machine |

Commands that fire the laser refuse to run without `--confirm-safety` (exit 3). Read [Safety](safety.md) first.

## Simulate

`kerf simulate PROJECT` is the command-line Virtual A5 (see [Running jobs](running-jobs.md#virtual-a5-dry-run)). It plans the project and runs it through the same preflight, G-code emission and streaming as `run`, but against Kerf's built-in simulator, so nothing can fire and `--confirm-safety` is not needed. Blocking preflight issues still stop it (exit 3). It always uses the active machine profile on the simulator: `--port` must be left out (or be `fake://`), any other value exits 2.

- `--speed N` plays the job at N times real time (greater than 0, at most 1000; default 100). `--instant` skips all motion delay. They exclude each other.
- On success it prints the lines sent, the job time on the machine at 1x, the wall time, the burn length (laser on), the travel length and the highest power. `--json` prints the same as one object.
- `--png FILE` draws what the simulator ran (burns dark red by power, rapids pale blue, bed outline) at `--px-per-mm` (default 2, at most 10). The folder of `FILE` must exist.
- Ctrl-C stops the simulated job and exits 130, like `run`.

## Values

- **Lengths:** `10`, `10mm`, `0.5in`, `3/8in`, `1 1/2in`. A length without a unit uses `--units` (default mm).
- **Ranges:** `MIN:MAX:STEP`, for example `--powers 10:100:10`.
- **Points:** `X,Y`, for example `--offset 5,5`.
- **`--origin`:** `absolute`, `user` or `current` (see [Concepts](concepts.md)). **`--anchor`:** `tl tc tr ml mc mr bl bc br`.

## Exit codes

| Code | Meaning |
|---|---|
| 0 | Success |
| 1 | Runtime error (bad file, I/O, validation) |
| 2 | Usage error |
| 3 | Safety refusal (missing `--confirm-safety`, or preflight blocked the job) |
| 4 | Machine error (alarm, GRBL error, disconnect) |
| 130 | Interrupted (Ctrl-C; the laser is stopped safely first) |

## Examples (planned)

```bash
kerf --units in gcode -o coaster.nc --origin user --anchor mc coaster.kerf
kerf --port auto check coaster.kerf
kerf --port auto run --confirm-safety coaster.kerf
kerf --json materials --category wood list
kerf testgrid --powers 20:100:20 --speeds 600:3000:600 --cell 10mm -o grid.kerf
```
