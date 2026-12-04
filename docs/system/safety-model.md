# Safety model

!!! info "Status: implemented in core and CLI (plan §5.4, §8, §10 A1/A5/A6); GUI parts planned"
    The controller (Task 12) and `JobService` (Task 15) implement these invariants against the simulator; `JobService` is the only path that starts a job and gates it on preflight and the safety ack. These are the invariants the implementation must meet and the tests that will check them. Nothing here has been verified on hardware; HIL (Task 25) is the final gate.

## Invariants (plan §5.4)

| # | Invariant |
|---|---|
| a | Programs start with `M5 S0` and end with `M5 S0`; default power mode is `M4` (D3). `M4` gives zero power when motion stops, so a stall, hold or USB drop does not leave a stationary beam. |
| b | No laser-firing command is sent unless `preflight()` returns no `block` issues and the session safety ack is set. |
| c | `stop()`, `disconnect()`, app exit, an unhandled exception in the controller thread, and the fire timer expiring all lead to laser off (`M5 S0` when idle-capable; otherwise `!` + `0x18`). |
| d | `fire()` is clamped to `fire_max_pct` and `fire_max_s`; in the GUI it is hold-to-fire. Profile defaults: 1.0 % and 10 s (data-model). |
| e | GRBL `$n=` writes happen only through `MachineService.write_setting()`, after the user confirms and after a `$$` backup file is written. |

## Amendments that tighten the invariants

- **A1** Console and pointer gating: `console_filter` blocks `$RST`, `$N`, `$n=`, and motion/laser words unless the ack is set and state is READY. `fire()` and `frame()` raise `SafetyAckRequired` without the ack.
- **A5** Safe-stop sequence: hold, wait for Hold/Idle, reset, wait for the welcome banner; `M5 S0` only if already idle. See [GRBL protocol](grbl-protocol.md#safe-stop-sequence-a5).
- **A6** `laser_on="M3"` layers add preflight warn `CONSTANT_POWER` and a per-job confirmation; on HOLD the controller sends realtime spindle stop `0x9E`.
- **Frame** uses power 0 by default (`frame_power_pct = 0`; the profile allows up to 2 %).
- **CLI** commands that fire the laser require `--confirm-safety`; without it they exit 2.
- **Rotary** jobs: `ROTARY_HOMING_ENABLED` blocks; `calibrated=false` warns.

The wizard safety acknowledgement reminds the operator to wear eye protection rated for the laser wavelength (roughly 445-455 nm for diode lasers). The app does not certify eyewear.

## Threat table (plan §8, summarised)

| Threat | Mitigation |
|---|---|
| Laser left firing while stationary | `M4` default, `M5 S0` on every exit path, fire timer, hold-to-fire, stop = hold + reset; HIL verifies |
| `$32=0` (laser mode off) | block `LASER_MODE_OFF` |
| S-max mismatch | block `S_MAX_MISMATCH` |
| Job outside bed/fixture; rotary over-wrap | block `OUT_OF_BED`; warn `FIXTURE_OUTSIDE`, `OVER_CIRCUMFERENCE`; frame before run |
| Rotary with homing on, or flat-bed scale | block `ROTARY_HOMING_ENABLED`; status-bar badge; `calibrated=false` warning |
| Wrong units | mm internally; DXF `$INSUNITS` honoured, unitless asks |
| Streamer desync | FIFO ack matching; `StreamerDesync` stops the job (T-02) |
| `error:N` mid-job | stop, never skip; report line and text |
| Hostile project/SVG/DXF/image | size and structure limits, safe XML, zip whitelist (D-05, I-04) |
| Crash mid-save | atomic writes (D-06) |
| UI freeze during a job | Esc/Stop call `Controller.stop()` directly; UI-04 |
| Wrong batch resumed | sha guard, copy-boundary resume (B-02, B-04) |

Also covered in §8: corrupt material DB, unplugged camera, stale camera alignment, unverified hardware facts (`verified=false`), unverified seed recipes (`UNVERIFIED_RECIPE`).

## Residual risks

- **GRBL executes whatever is already buffered after the host dies.** The operator must stay present; the wizard states this. After an unexpected host exit, up to one RX buffer (127 usable bytes) of motion may still run.
- **M3 layers** burn at constant power; a stall during an M3 layer is not self-limiting. A6 mitigates with spindle stop on HOLD, a warning and a confirmation, but a host crash still leaves the buffered state to GRBL (named in the amended §8 residual-risk row).
- Unverified A5 and R3 facts (steps, roller diameter, air control, USB-disconnect behaviour) until Task 2 and Task 25.
- `G10 L20 P1 X0 Y0` (set origin, C-19) writes persistent G54 to EEPROM; it is limited to explicit user actions.
- Seed material settings are starting points; wrong settings for a given unit are expected until the operator runs a test grid.

## What exists today

Only the test-side guards: the network guard and the layering guard ([Testing](testing.md)). No controller, preflight or emitter exists.
