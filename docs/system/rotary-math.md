# Rotary math

!!! info "Status: partly implemented (research D6, plan §4.5, §10 A4/A10/A11)"
    Done: `kerf/plan/rotary.py` and the rotary Y and feed scaling in `apply_job_transforms` (Task 8). The preview wrap (Task 9) and the GUI flow (Task 20: `kerf/gui/rotary_dialog.py`, `kerf/app/workflows.py`) are done. The ATOMSTACK R3 values (3200 steps/rev, 20 mm roller) are placeholders marked `verified=false` until measured.

## Derivation (D6)

The R3 replaces the Y motor. GRBL converts commanded Y (mm) to steps with `$101` (steps per mm of the belt). On a roller rotary, the object surface moves as far as the roller surface does, provided it does not slip:

```
surface_mm_per_step = pi * D_roller / steps_per_rev
commanded_Y         = surface_Y * steps_per_rev / (pi * D_roller * $101)
y_scale             = steps_per_rev / (pi * D_roller * $101)
```

The object diameter does not enter. It affects only the circumference limit (`pi * D_object`, preflight warn `OVER_CIRCUMFERENCE`) and the preview wrap band.

`initial_y_scale(steps_per_rev, roller_d_mm, y_steps_per_mm)` implements this. Test X-01: `initial_y_scale(3200, 20, 80) = 3200 / (pi * 20 * 80)`, about 0.6366.

The design never rewrites `$101`: scaling happens while emitting, so no EEPROM writes occur and there is no value to forget to restore.

## Applied in the transform stage

`apply_job_transforms` multiplies Y by `y_scale` for travel and burn moves; X is untouched (J-04). `RotarySettings.y_invert: bool = False` handles direction; the scale stays positive.

## Feed scaling (A10)

GRBL interprets F along the commanded vector. To keep true surface speed, each move's feed becomes

```
F_cmd = F_surface * |delta_commanded| / |delta_surface|
```

For a pure X move the factor is 1; for a pure Y move it is `y_scale`. The result is clamped to `$110`/`$111`, with warn `FEED_CLAMPED`. `est_seconds` is recomputed after transforms. Tests J-08, X-05.

## Preview unscaling (A11)

The preview calls `parse_gcode(lines, y_scale=...)`, which divides Y by `y_scale` to show surface coordinates. The round-trip of a rotary plan must equal the pre-scale surface moves (X-06). The canvas shows the wrap band.

## Registration interaction (A4)

Registration maps document to work coordinates before the rotary scale. Machine points captured in rotary mode have Y divided by `y_scale` before the fit.

## Calibration

`calibrated_y_scale(current, commanded_mm, measured_mm) = current * commanded_mm / measured_mm`. It raises `ValueError` if `measured <= 0` or the ratio falls outside [0.5, 2] (X-02). Procedure (Task 20): burn `rotary_test_doc(length_mm=100)`, measure the line, enter the length, the wizard stores the new `y_scale` and sets `calibrated=true`. A rotary job with `calibrated=false` warns (`ROTARY_UNCALIBRATED`, added by `default_preflight`). HIL target: a commanded 100 mm on a can measures within +/-0.5 mm after one pass.

Preflight rules: rotary enabled with `$22=1` blocks (`ROTARY_HOMING_ENABLED`); design height above `pi * D_object` warns (X-03). See [G-code](gcode.md).
