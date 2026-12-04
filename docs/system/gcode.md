# G-code: emitter, parser, preflight

!!! info "Status: implemented (plan §4.3, §5.2, §10 A2/A3/A6/A7/A13/A26)"
    Done: Task 9 (`kerf.gcode`: emitter, parser, preflight, headless render; 12 golden projects regenerated only by `scripts/gen_golden.py --accept`). Not yet run on a real A5 (Task 25).

## Emitter contract (plan §4.3)

```python
@dataclass(frozen=True)
class EmitOptions: s_max: int; air: Literal["manual","M7","M8"]; decimals: int = 3; header_comment: bool = True

def emit_gcode(plan: JobPlan, opt: EmitOptions) -> Iterator[str]
    # Contract: first non-comment lines: "G21", "G90", "M5 S0";  each toolpath: air on/off per opt, "M4"/"M3",
    # G0 for power==0 travel, G1 with F only when changed and S only when changed; S = round(power*s_max);
    # last lines: "M5 S0", air off (if not manual), "G0 X.. Y.." only if requested (no auto-return in v1).
    # Never emits: G20, G28, G30, $-commands, M3/M4 without S, any Z word, any line > 70 chars.
    # Deterministic: same (plan, opt) -> byte-identical output.
```

### Modal rules (A7, amending the text above)

- G0 is used **iff** `feed is None`.
- Power-0 moves that have a feed are emitted as `G1 ... S0` (overscan keeps constant speed).
- Laser enable is always `M4 S0` / `M3 S0`, never bare.
- After `M5 S0` the emitter forgets the S and F modal state.
- A power that rounds to S0 is emitted as travel (E-03).

### Number formatting and determinism (§5.2, A26)

- Numbers use `f"{v:.{n}f}"`; `-0.000` is normalised to `0.000`. No dict-order, set-order, locale or float-repr dependence.
- Coordinates are quantised to `10^-decimals` at the IR-to-emit boundary (`round`, half-even) before formatting (A26).
- Dependencies are pinned exactly in `uv.lock`.
- **Golden files:** 12 golden projects in `tests/golden/` (`*.kerf` and `*.nc`; each primitive, fill, raster, rotary, registration, origins). Vector goldens are byte-identical across OSes. Raster goldens are byte-identical on the reference OS (Linux x86-64) and compared move-by-move with a 1-pixel / 1-S-unit tolerance elsewhere. `scripts/gen_golden.py` prints a diff and regenerates only with `--accept`; the set is reviewed by hand before commit. CI runs the comparison on three OSes.
- Invariant property tests (E-04): never `G20`, `G28`, `$`, `Z`, lines over 70 chars, `-0.000`, `nan`, `inf`.

## Parser subset

`parse_gcode(lines) -> Iterator[Move]` accepts `G0 G1 G21 G90 G91 M3 M4 M5 S F X Y` and comments (`;` and `()`). Anything else (`G2`, `G20`, unknown words, garbage) raises `GcodeParseError(line_no)` (E-07). A11 adds a `y_scale` parameter for rotary preview. Round trip `parse_gcode(emit_gcode(plan))` equals the plan moves within `10^-decimals` (E-05).

## Preflight

`preflight(plan, doc, ctx, machine, fixture, live) -> list[PreflightIssue]` is the **sole owner of every issue code** (A2). `PreflightIssue(code, severity in {block, warn}, message)`. `LiveMachineFacts(settings, state, wpos, safety_ack)` supplies the live `$$` values and state.

| Code | Severity | Source | Meaning |
|---|---|---|---|
| `OUT_OF_BED` | block | §4.3, A3 | checked against `travel_bounds` (overscan included) |
| `LASER_MODE_OFF` | block | §4.3 | `$32 != 1` |
| `S_MAX_MISMATCH` | block | §4.3 | `$30 != profile.s_max` |
| `ALARM_STATE` | block | §4.3 | machine in alarm |
| `NOT_IDLE` | block | §4.3 | machine not idle |
| `ROTARY_HOMING_ENABLED` | block | §4.3, X-03 | rotary enabled with `$22=1` |
| `NO_SAFETY_ACK` | block | §4.3 | session safety acknowledgement missing |
| `CURRENT_POS_UNKNOWN` | block | §4.3, J-02 | `current_position` mode without `current_wpos` |
| `REGISTRATION_STALE` | block | A4 | WCO changed since registration capture |
| `OVER_CIRCUMFERENCE` | warn | §4.3, A2 | design height exceeds pi x object diameter |
| `FIXTURE_OUTSIDE` | warn | §4.3 | job outside the honeycomb fixture |
| `UNVERIFIED_RECIPE` | warn | §4.3, A2 | reads `layer.material_recipe_id` via `recipe_verified` callable in `ctx` |
| `AIR_MANUAL_REMINDER` | warn | §4.3 | air is manual |
| `BOUNDS_UNVERIFIED` | warn | A3 | no session origin confirmation |
| `CONSTANT_POWER` | warn | A6 | an `M3` layer is present; also needs a per-job confirmation |
| `BANDWIDTH` | warn | A13 | estimated bytes/s over 80% of `baud/10` |
| `FEED_CLAMPED` | warn | A10 | rotary feed clamped to `$110`/`$111` (owner not stated in the spec; see note) |

**Ownership rules.** `OVER_CIRCUMFERENCE` and `UNVERIFIED_RECIPE` are preflight codes only (A2). Planner warnings (`PlanWarning`) keep `OPEN_PATH_FILL`, `EMPTY_LAYER` and `TINY_SEGMENT`. The fixture comes from `AppPrefs.setup_profile` to `MachineProfile.setup_profiles[...]` (A2).

!!! note "Spec ambiguity"
    A10 names `FEED_CLAMPED` as a warning raised by `apply_job_transforms`, but A2 says only preflight owns issue codes and planner warnings are the three listed above. The spec does not resolve which side owns it; this page lists it with preflight codes pending a decision.

Preflight also keeps the §5.4b invariant: nothing that fires the laser is sent unless it returns no `block` issues and the session safety ack is set. See [Safety model](safety-model.md).

## See also

[Job pipeline](job-pipeline.md), [Rotary math](rotary-math.md), [Testing](testing.md).
