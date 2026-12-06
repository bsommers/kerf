# Running jobs

!!! info "Status: command line (Tasks 12, 15), the GUI Machine dock and wizard (Task 18) the Virtual A5 dry-run window and `kerf simulate` available"
    `kerf run`, `frame`, `home` and `unlock` and the GUI controls work against the simulator, and Machine > Connect Virtual A5 lets you watch a job run on screen. They have not been tested on a real A5 yet (Task 25). Where the specification does not give exact wording or layout, this page says so.

!!! warning
    Read [Safety](safety.md) first. Wear eye protection rated for the laser's wavelength, keep the machine in sight, and use scrap material while testing.

## Connect

Kerf lists serial ports with CH340 and CP210x adapters first, and can auto-detect the port. You pick the port, Kerf opens it at the profile's baud rate, reads the start-up banner, and reads the controller settings (`$$`) and version (`$I`). When the board does not send a banner within about 2.5 s, Kerf sends a line break and `$I` to wake it.

The status area shows the machine state and position in your display unit.

## Virtual A5 (dry run)

**Machine > Connect Virtual A5 (simulator)** connects the Machine dock to Kerf's built-in GRBL simulator and opens a window showing the A5 bed (and the 380 x 284 mm honeycomb area as a dashed outline). It is a dry run: no hardware is involved and nothing can fire. Start a job as usual (Ctrl+Enter); it goes through the same planning, preflight, safety acknowledgement and streaming as on a real machine, and you watch the head move and burn marks appear. Burns are red (darker means more power) and rapid moves are pale blue; a glow around the head marker shows the laser is on.

The **Speed** box plays the job at 1x (real time), 2x, 5x, 10x, 25x, 50x or 100x, and you can change it while a job runs. Labels show the head position, machine state and laser power. **Clear trail** wipes the marks without touching the job. Disconnecting detaches the window; its image stays until you clear it or connect again.

From a terminal, `kerf simulate PROJECT` does the same dry run without a window and reports the burn and travel lengths and the machine time; `--png FILE` saves an image of what ran (see [Command line](cli.md#simulate)).

## Console

The console shows traffic and lets you type GRBL commands. To stop a mistake from firing the laser, the console filter (amendment A1):

- always blocks `$RST`, `$N...` and `$n=` setting writes (settings go through a separate, confirmed route with a backup);
- blocks lines with `M3`, `M4`, `S` followed by a value above zero, `G0` or `G1`, unless you have acknowledged safety **and** the machine is ready;
- rejects commands while a job is running or paused.

The console keeps the last 5000 lines on screen; the full log goes to a file.

## Jog

The jog pad moves the head by a step size you choose. Defaults: steps of 0.1, 1, 10 and 50 mm and a feed of 3000 mm/min. Jog moves are cancellable and are ignored unless the machine is ready.

| Key | Action |
|---|---|
| Arrow keys | Jog by the current step |
| Shift + arrow | Step times 10 |
| Alt + arrow | Step times 0.1 |
| Page Up / Page Down | Change the step size |

Jog and Space keys act only when the Machine panel has focus, or when you toggle **jog mode** on (shown in the status bar). This stops typing in a text field from moving the laser.

With a rotary enabled, Y jog is labelled "rotate".

## Home and unlock

- **Home** (Ctrl+H) runs `$H`. It is disabled when the profile says there are no homing switches, which is the A5 default.
- **Unlock** runs `$X` to clear an alarm lock. Find out why the alarm happened first; see [Troubleshooting](troubleshooting.md#grbl-alarms).

## Set origin and go to a position

- **Set origin** makes the head's current position the work origin (`G10 L20 P1 X0 Y0`). This writes to the controller's persistent memory, so Kerf does it only when you press the button.
- **Go to** moves to a position you type. It is cancellable.

## Frame

**Frame** (Ctrl+F) traces the job's bounding rectangle so you can check placement. With the default frame power of 0 the laser stays off. A profile can set a low frame power (0 to 2 %); in that case framing fires the laser, so wear eyewear. Frame needs the safety acknowledgement.

## Fire pointer

Hold-to-fire gives a low-power dot for aiming. Power and time are capped by the profile (default 1 % and 10 s). The beam turns off when you release the button, when the time cap expires, or on any error. The command line has no fire command by design.

## Start-job wizard

Run starts with **Ctrl+Enter**, which opens the wizard. The Start button stays blocked until you have acknowledged safety and preflight has no blocking issue. The steps are:

1. **Safety acknowledgement.** Eyewear rated for the laser wavelength, air assist, and watching the machine.
2. **Focus.** The A5 is fixed focus: set the height with the gauge. With the honeycomb, allow +22 mm.
3. **Air.** In `manual` mode: "turn the pump on".
4. **Preflight list.** Every issue is shown. Blocking issues stop the job.
5. **Frame.**
6. **Start.**

The wizard's **Preview...** button opens the Preview window. It draws the job from the G-code Kerf will send, with a scrubber for the time position. **Play** animates the job from the scrubber's position (from the start if the scrubber is at the end) at 1x, 2x, 5x, 10x (the default), 25x, 50x or 100x; **Pause** stops it, and dragging the scrubber while it plays moves the playhead. This replays the toolpath on screen only. To dry-run the whole machine flow, use the Virtual A5 below.

## Pause, resume, stop

| Action | Key |
|---|---|
| Pause / resume | Space |
| Stop | Esc |

Esc stops only when a job is running or paused. The toolbar Stop button is always live. The Stop action never waits on the interface.

**Safe stop** (amendment A5): Kerf sends a feed hold, waits up to 2 s for the hold to complete, then sends a soft reset, and waits for the controller to restart before accepting more commands. If the machine is already idle and not running a job, it only sends `M5 S0`. Disconnecting and closing the app use the same sequence.

!!! note
    GRBL executes whatever is already in its buffer. If the computer crashes mid-job, the controller may keep running a few buffered moves. Stay at the machine.

## Progress and errors

The app shows progress and estimated time remaining. A job is finished only when every line is acknowledged **and** the machine reports Idle.

If the controller reports an `error:N` during a job, Kerf stops the job and reports the G-code line and the error text. It never skips an error. An alarm stops the job and cannot be resumed.

## Preflight

Before any laser-firing command, Kerf checks the job. Exact message wording is not fixed in the specification; the codes are.

**Blocking** issues stop the run:

| Code | Cause |
|---|---|
| `OUT_OF_BED` | Travel, including overscan, leaves the bed |
| `LASER_MODE_OFF` | Controller `$32` is not 1 |
| `S_MAX_MISMATCH` | Controller `$30` differs from the profile's S-max |
| `ALARM_STATE` | The controller is in alarm |
| `NOT_IDLE` | The controller is not idle |
| `ROTARY_HOMING_ENABLED` | A rotary job with homing enabled in the controller |
| `NO_SAFETY_ACK` | The safety acknowledgement is not set; it is needed again for every job |
| `CURRENT_POS_UNKNOWN` | `current_position` mode without a known head position |
| `REGISTRATION_STALE` | The work offset changed since the registration points were captured |

**Warnings** do not stop the run but are listed in the wizard:

| Code | Cause |
|---|---|
| `OVER_CIRCUMFERENCE` | Design is taller than the object's circumference |
| `FIXTURE_OUTSIDE` | Job falls outside the honeycomb |
| `UNVERIFIED_RECIPE` | A layer uses a seeded recipe not verified on hardware |
| `AIR_MANUAL_REMINDER` | Air assist is manual; switch the pump on yourself |
| `BOUNDS_UNVERIFIED` | You did not confirm the head was at the bed corner when the origin was set |
| `CONSTANT_POWER` | A layer uses `M3` |
| `BANDWIDTH` | Estimated data rate is over 80 % of what the baud rate carries |
| `FEED_CLAMPED` | A rotary feed rate was limited to the controller's maximum |

Planner warnings (`OPEN_PATH_FILL`, `EMPTY_LAYER`, `TINY_SEGMENT`) appear alongside them. An uncalibrated rotary also produces the warning `ROTARY_UNCALIBRATED` when a rotary job starts, and a design taller than the object circumference produces `OVER_CIRCUMFERENCE`.

You can run the offline checks without a machine, with `kerf check` (see [Command line](cli.md)).
