# Job pipeline

!!! info "Status: partly implemented (plan §3, §4.2-4.3, §10 A4/A10/A11/A12)"
    Done: Task 5 (line planner), Task 6 (fill), Task 7 (raster, `RasterRows`), Task 8 (`plan_job`, `apply_job_transforms`, estimate, rotary scale) and Task 12 (streamer and controller). Task 9 (G-code emitter, parser, preflight, preview render) and Task 15 (`JobService`) are done too.

All G-code comes from one path. The same stages serve the GUI, the CLI and the batch runner.

```mermaid
flowchart LR
    D[Document + AssetStore] --> P["plan_job()"]
    M[MachineProfile] --> P
    P --> J["JobPlan (IR, mm, power 0..1)"]
    J --> T["apply_job_transforms()"]
    C[JobContext] --> T
    T --> E["emit_gcode()"]
    E --> L[G-code lines]
    L --> PF["preflight()"]
    F[Fixture, LiveMachineFacts] --> PF
    PF -- "no block issues + safety ack" --> S[Streamer]
    S --> K[Controller]
    K --> SER[serial / FakeGrbl]
    L --> PA["parse_gcode(y_scale=...)"]
    PA --> PV[Preview / PNG render]
```

## Stages

| Stage | Function | Purity | Notes |
|---|---|---|---|
| Plan | `plan_job(doc, assets, machine) -> JobPlan` | pure; only `AssetStore.read` does I/O | per layer (`output=true`, list order), shapes, mode planner (line/fill/image), passes expanded |
| Transform | `apply_job_transforms(plan, doc, ctx) -> JobPlan` | pure | anchor/origin, registration, rotary scale |
| Emit | `emit_gcode(plan, opt) -> Iterator[str]` | pure, deterministic | see [G-code](gcode.md) |
| Preflight | `preflight(plan, doc, ctx, machine, fixture, live)` | pure | sole owner of issue codes (A2) |
| Stream | `Streamer` + `Controller.run_job` | threaded | see [GRBL protocol](grbl-protocol.md) |

## IR

`Move(x, y, power, feed)` in mm, machine frame after transforms; `power` is a 0..1 fraction of S-max; `feed is None` means rapid. `Toolpath(layer_id, mode, laser_on, air, moves)` carries `mode in {line, fill, image}` and `laser_on in {M4, M3}`. `JobPlan` holds `toolpaths`, `bounds` (burn moves), `travel_bounds` (overscan included), `est_seconds`, `warnings`.

**A12 - raster IR.** The raster toolpath is a `RasterRows` object (re-iterable; each row is numpy arrays `x0, x1, power`), not `Move` objects. Bounds and the estimate are computed analytically from the rows. This bounds memory for large images (target: under 400 MB for 200x200 mm at 254 DPI, re-baselined in Task 7).

## Transform order (A4, A10, Task 8)

1. Per layer, shapes, mode planner, passes (inside `plan_job`).
2. **Registration (document coordinates) XOR anchor/origin shift.** If `job.registration` is set it replaces the anchor shift; they are not stacked (A4). Registration maps document coordinates to work coordinates, before the rotary scale.
3. **Rotary:** multiply Y by `y_scale` and scale each move's F (A10; see [Rotary math](rotary-math.md)). `est_seconds` is recomputed after the transforms.

Origin modes: `absolute` (relative to the work origin the operator set at the bed corner, A3), `user_origin` and `current_position` (anchor of the burn bounds lands at the origin; `current_position` needs `ctx.current_wpos`).

## Preview = parse(emit) (D4, A11)

No code draws the preview from anything except `parse_gcode(emit_gcode(...))` (§5.3). For rotary jobs the preview calls `parse_gcode(lines, y_scale=...)`, which divides Y by `y_scale` so it shows surface coordinates; the canvas shows the wrap band (X-06). `kerf/gcode/render.py` (Pillow, Qt-free, A17) renders parsed moves to PNG for `kerf preview` and golden image tests. The round-trip invariant is test E-05.

## Concurrency

Plan and emit run in a spawn-context `ProcessPoolExecutor` (A14). Only the streaming stage runs on the controller thread.

## Sequence for `kerf run`

```mermaid
sequenceDiagram
    participant U as User / CLI
    participant JS as JobService
    participant PL as plan_job + transforms
    participant EM as emit_gcode
    participant PF as preflight
    participant CT as Controller
    participant G as GRBL
    U->>JS: run(project, --confirm-safety)
    JS->>PL: plan (process pool)
    PL-->>JS: JobPlan
    JS->>EM: emit
    EM-->>JS: lines
    JS->>PF: preflight(plan, doc, ctx, machine, fixture, live)
    PF-->>JS: issues
    alt any block issue or no safety ack
        JS-->>U: refuse, nothing sent
    else clear
        JS->>CT: run_job(lines, total)
        loop character counting
            CT->>G: line (if it fits RX buffer)
            G-->>CT: ok / error:N
        end
        CT->>G: ? (status poll)
        G-->>CT: <Idle|...>
        CT-->>JS: JobFinished(ok=True) after all acks and Idle (A8)
    end
```

Contract names above (`JobService.run`) are illustrative of the services layer in plan §3/§4.6; the exact service method signatures are not specified in the plan.
