# Contributing

!!! info "Status: workflow in force for the scaffold; most of the code is still planned"
    Tasks 1 and 3 are done. See [Roadmap](roadmap.md). Plan §10 amendments override earlier plan text.

## Setup

Requires Python 3.12 or 3.13 (`requires-python = ">=3.12,<3.14"`) and [uv](https://docs.astral.sh/uv/).

```bash
uv sync                          # creates .venv in the repo (never /tmp)
scripts/verify.sh --quick        # lint, types, smoke, unit
scripts/verify.sh                # every tier except hil
```

Keep large build and test output (virtual environments, build directories, scratch files) inside the repo (`.venv/`, `build/`, both git-ignored) or on a regular disk, not in a RAM-backed `/tmp`. Runtime dependencies are those in `pyproject.toml`; dev group: pytest, pytest-qt, hypothesis, ruff, mypy.

## Workflow

1. Pick one task from the plan (§7). Respect the dependency graph.
2. **Tests first.** Write the matrix cases listed for the task, tag them with `@pytest.mark.case("ID")`, put them in `tests/<tier>/`, and confirm they fail for the stated reason.
3. Implement the minimum.
4. Run the task's verify command (for example `scripts/verify.sh --only "units or geometry"`), then the full `scripts/verify.sh` before finishing.
5. **One task per commit.**
6. Contracts in plan §4 are frozen by the tests of Tasks 3-12: changing a signature means changing the plan first.
7. If a reviewer amendment (§10) conflicts with earlier text, §10 wins.

Commit attribution trailers are not required by this project.

## Code rules

- **mm only.** All internal values are millimetres; G-code is always `G21 G90`. Inches exist only in `kerf/core/units.py`, UI widgets and CLI argument parsing.
- **Pure planner.** `plan_job`, `apply_job_transforms`, `emit_gcode`, `parse_gcode` are pure and deterministic: no dict/set order, locale or float-repr dependence; format with `f"{v:.{n}f}"`.
- **No Qt in core.** `PySide6` only in `kerf.gui` and `kerf.qtbridge`; the layering test enforces it. The serial I/O thread never touches Qt objects.
- **UI thread stays free.** No serial I/O, planning, emitting or large imports on it.
- **Atomic writes.** Temp file, `fsync`, `os.replace` for every persisted file.
- **No network**, telemetry or auto-update; the suite blocks non-loopback sockets.
- **Robust loading.** Validate size and structure before allocating; no external references or entities in SVG; whitelist zip members; cap image pixels.
- **Cross-platform.** `pathlib`, no shell-outs, no POSIX-only APIs, never parse port names for meaning.
- **Typing and lint.** `mypy --strict` over `kerf`, ruff clean (line length 100).
- **Safety.** Follow [Safety model](safety-model.md); `$n=` writes only via `MachineService.write_setting()`.

## Dependency policy (plan §5.10)

Dependencies are exactly those in research.md D1. Adding one requires a new research.md entry first. Versions are pinned exactly in `uv.lock`, which matters for cross-OS golden files.

## Reusable tooling

Keep reusable tooling on disk under `scripts/` and `tests/`: `scripts/verify.sh`, `scripts/matrix_coverage.py`; planned: `scripts/probe_machine.py`, `scripts/gen_golden.py` (regenerates goldens only with `--accept`), `scripts/gen_camera_fixtures.py`.
