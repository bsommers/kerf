# Testing

!!! info "Status: tiers, guards, verify gate and matrix tool implemented (Task 1); most tests are planned"
    Present today: `tests/unit/test_layering.py`, `test_matrix_coverage.py`, `test_units.py`; `tests/smoke/test_cli_help.py`; `tests/security/test_no_network.py`. The matrix has 148 IDs in total (per docs/CHECKPOINT.md, which recorded 3 covered); everything else arrives with its task.

The exhaustive pre-build matrix (plan §6 and the §10 amendments) is written before the code. Each task writes its tests first and confirms they fail for the stated reason.

## Tiers

| Tier | Scope |
|---|---|
| `smoke` | under 10 s: import, CLI help, one golden |
| `unit` | single module |
| `integration` | multi-module with FakeGrbl, DB, files |
| `system` | CLI/GUI end to end on fakes (`pytest-qt`, offscreen) |
| `perf` | timing and memory budgets |
| `stress` | concurrency and volume |
| `torture` | fault injection |
| `security` | hostile input and isolation |
| `hil` | hardware in the loop; manual; excluded from `verify.sh` |

### Directory-based tier enforcement

`tests/conftest.py` derives each test's tier from its top-level directory: `tests/<tier>/...` gets the matching marker added automatically. A test outside a known tier directory aborts collection with a `UsageError` listing the misplaced node ids. Do not write `@pytest.mark.unit` by hand. `pyproject.toml` registers all markers and sets `--strict-markers`, `--strict-config`, `filterwarnings = ["error"]` and `xfail_strict = true`. `norecursedirs` skips `fixtures` and `support`. The conftest also sets `QT_QPA_PLATFORM=offscreen` before any Qt import and prints a per-tier summary at the end.

## Case markers and matrix coverage

Each matrix ID (for example `U-01`, `C-03`) is linked to a test with `@pytest.mark.case("U-01")`. `scripts/matrix_coverage.py` collects IDs from the first cell of the §6 table rows plus bolded IDs after the `## 10. Review amendments` heading, scans `tests/**/*.py` with `ast` for real `case(...)` decorators (strings in test data do not count), and prints `matrix: N/M covered`.

```text
python scripts/matrix_coverage.py [--plan PATH] [--tests DIR] [--strict]
```

It exits 1 for `case` markers whose ID is not in the plan, and with `--strict` also for uncovered IDs. `verify.sh` runs it without `--strict`. Strict mode stays off until the remaining uncovered IDs (hardware-only cases among them) are covered. Plan §9 also describes a `tests/.expected_count` floor that fails the gate if the pytest count drops; that file is not implemented yet.

## Network guard

`tests/support/netguard.py`, installed at conftest import time (SEC-01). It patches `socket.socket.connect`, `connect_ex` and `socket.getaddrinfo`. Loopback hosts, an empty host, `None` and AF_UNIX are allowed; anything else raises `NetworkBlockedError`. That exception is deliberately a `RuntimeError`, not an `OSError`, so code catching `OSError` for "network down" cannot swallow a guard violation. Enforces §5.9 (no network, no telemetry).

## Layering guard

`tests/support/layering.py` and `tests/unit/test_layering.py` (SEC-02); see [Architecture](architecture.md#layering-rule). Fixture packages `tests/fixtures/layering/{goodpkg,badpkg}` prove the guard both passes and fires.

## `scripts/verify.sh`

The gate. It runs from the repo root and exits non-zero on any failure.

```text
scripts/verify.sh                 lint + types + every tier except hil
scripts/verify.sh --quick         lint + types + smoke + unit
scripts/verify.sh --tier T ...    only the given tier(s) (repeatable)
scripts/verify.sh --only EXPR     pytest -k EXPR (combinable with --tier/--quick)
scripts/verify.sh --no-lint       skip ruff/mypy (fast inner loop)
```

Sequence: `uv run --locked ruff check .`, `ruff format --check .`, `mypy`; then `pytest -m "(<tiers>) and not hil" [-k EXPR]`; then `scripts/matrix_coverage.py`. Details: `--tier hil` is rejected (exit 2) and an unknown tier is rejected (exit 2). Default tiers are `smoke unit integration system security stress torture perf`. Pytest exit code 5 (nothing collected) is treated as success so empty tiers do not fail early tasks. Examples: `scripts/verify.sh --only "units or geometry"`; `scripts/verify.sh --tier integration --tier stress --only controller`.

Tooling config (`pyproject.toml`): ruff line length 100, rules `E F W I B UP SIM RUF PT S N`, ignoring `S101` and `SIM114`; `docs` and `tests/fixtures` are excluded. mypy is `strict` over the whole `kerf` package.

## HIL checklist

Manual, on the real A5 (Task 25). The checklist is [`checklists/hil.md`](../specs/001-kerf-laser-app/checklists/hil.md); results go to `docs/hardware/a5-hil-results.md`. Items include: banner and `$$` match, origin corner and jog directions, frame within +/-0.5 mm, fire pointer auto-off, stop during a burn leaves the laser off, USB unplug behaviour, 50x50 mm cut through 3 mm basswood, test grid, camera residual of 1.0 mm or better, registration on a placed coaster, R3 calibration within +/-0.5 mm, and a 3-copy batch with `--resume`. The operator must have eye protection rated for the wavelength, air assist and scrap material.

## Performance budgets (plan §2, §9)

| Budget | ID | Tier |
|---|---|---|
| Emit 100k-segment vector job under 2 s | PERF-01 | perf |
| Raster 200x200 mm @ 254 DPI: under 15 s, under 400 MB RSS (A12; R-06 matrix text says 500 MB) | R-06 | perf |
| UI event-loop stall under 50 ms during a 50k-line stream with 5 Hz status (hard limit in the full gate on the Linux build host; report-only on all GitHub CI runners via `KERF_UI04_REPORT_ONLY=1`; Windows/macOS still to be measured on real PCs) | UI-04 | perf |
| Canvas pan/zoom with 5k shapes: p95 frame under 16 ms | UI-06 | perf |
| Camera alignment residual 1.0 mm or better; rotary calibration +/-0.5 mm | - | hil |

Run with `scripts/verify.sh --tier perf`.
