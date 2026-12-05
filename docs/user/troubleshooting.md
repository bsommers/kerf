# Troubleshooting

!!! info "Status: reference now, app behaviour planned"
    The GRBL tables below describe the controller and apply today. The Kerf-specific parts (preflight messages, connection handling) describe planned behaviour. Kerf shows alarm and error text from these same GRBL 1.1 tables.

## Serial port problems

| Symptom | Things to try |
|---|---|
| No port listed (Linux) | Check the cable (some are charge-only). Run `ls /dev/ttyUSB* /dev/ttyACM*`. Make sure you are in the `dialout` group and logged in again after adding it, see [Installation](installation.md#serial-access) |
| "Permission denied" (Linux) | Same as above: `sudo usermod -aG dialout $USER`, then log out and in |
| No COM port (Windows) | Install the CH340 driver for your board, replug, check Device Manager |
| Port busy | Close any other sender or serial monitor that has the port open |
| Connects but no response | Check the baud rate in the machine profile (115200 by default). Kerf sends a line break and `$I` if no start-up banner arrives within about 2.5 s |
| Wrong port chosen | Kerf ranks CH340 and CP210x adapters first; it does not guess what a port name means. Pick the port yourself |
| Machine position wrong after a USB drop | Assume the controller may have reset and lost position. Re-set the work origin before running again |

## GRBL alarms

An alarm locks the machine. Find out the cause, then clear it with Unlock (`$X`) or a reset. Do not unlock and carry on without checking the machine.

| Alarm | Meaning |
|---|---|
| 1 | Hard limit triggered. Position may be lost; re-home if you have homing |
| 2 | Soft limit: the target is beyond the machine travel |
| 3 | Reset while in motion. Position may be lost |
| 4 | Probe fail: probe not in the expected state at the start of a probe cycle |
| 5 | Probe fail: probe did not contact the workpiece |
| 6 | Homing fail: reset during the homing cycle |
| 7 | Homing fail: safety door opened during homing |
| 8 | Homing fail: cycle failed to clear the limit switch |
| 9 | Homing fail: no limit switch found within the search distance |

The A5 profile assumes no homing switches, so Home is disabled and homing alarms should not occur.

## GRBL errors

An `error:N` reply means the controller rejected a line. During a job Kerf stops the job and shows the line and the text. Common codes:

| Error | Meaning |
|---|---|
| 1 | G-code word letter not found |
| 2 | Numeric value badly formatted or missing |
| 3 | `$` command not recognised or supported |
| 5 | Homing cycle not enabled (`$22=0`). Expected on a machine without switches |
| 8 | `$` command allowed only when the machine is idle |
| 9 | G-code locked out during alarm or jog state. Unlock first |
| 10 | Soft limits cannot be enabled without homing |
| 11 | Maximum characters per line exceeded |
| 15 | Jog target exceeds machine travel; the jog is ignored |
| 16 | Jog command has no `=` or has a prohibited G-code |
| 17 | Laser mode requires a PWM output |
| 20 | Unsupported or invalid G-code command |
| 21 | More than one G-code command from the same modal group in a line |
| 22 | Feed rate has not been set |

GRBL has more codes than these; the full list is in the GRBL 1.1 documentation.

## Preflight messages

Each preflight issue has a code. The exact message wording is not fixed in the specification, so find your code here. The full list is in [Running jobs](running-jobs.md#preflight).

| Code | What to do |
|---|---|
| `LASER_MODE_OFF` | The controller's `$32` is not 1. Laser mode must be on. Kerf does not change settings itself; set it with your usual GRBL tool after backing up your settings |
| `S_MAX_MISMATCH` | The controller's `$30` differs from the profile. Fix the profile's S-max or the controller's `$30` (commonly 1000 or 255) |
| `OUT_OF_BED` | Move or shrink the design, or check the work origin. Overscan counts |
| `ALARM_STATE` | Clear the alarm, see above |
| `NOT_IDLE` | Wait for the machine to finish, or stop it |
| `NO_SAFETY_ACK` | Complete the safety step in the wizard |
| `CURRENT_POS_UNKNOWN` | Connect and wait for a position report, or use another origin mode |
| `ROTARY_HOMING_ENABLED` | Turn homing off in the controller before a rotary job |
| `REGISTRATION_STALE` | The work origin changed after you captured points. Capture them again |
| `OVER_CIRCUMFERENCE` | The design is taller than the object's wrap; reduce its height |
| `FIXTURE_OUTSIDE` | The job extends past the honeycomb outline |
| `UNVERIFIED_RECIPE` | The settings are an unverified starting point; run a test grid |
| `BOUNDS_UNVERIFIED` | Confirm the head was at the bed corner when you set the origin |
| `BANDWIDTH` | The job needs more data than the baud rate carries. Raise the line interval or reduce image detail |
| `FEED_CLAMPED` | A rotary feed was limited to the controller's maximum |
| `ROTARY_UNCALIBRATED` | Run the rotary [calibration wizard](rotary.md#calibration-wizard) |

## Other symptoms

| Symptom | Likely cause |
|---|---|
| Rotary pattern is stretched or squashed | The y-scale is not calibrated. Run the [calibration wizard](rotary.md#calibration-wizard) |
| Design is mirrored or on the wrong side | The origin corner in the profile does not match the machine. Jog +X and +Y and update the profile |
| Engraving is offset from the camera view | The camera alignment is for another setup. Re-align for the active setup profile |
| Cut does not go through | Power too low or speed too high, or unfocused. Run a test grid; add passes |

If something unsafe happens, stop the job and cut power first, and diagnose afterwards.
