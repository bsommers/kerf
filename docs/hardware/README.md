# Hardware records

## Probe the machine (Task 2)

This reads what the controller reports about itself. It sends only `$I`, `$$`, `$G` and `?`: no motion, no
setting writes and no soft reset. Opening the serial port resets many boards, so do not run it during a job.

1. Power the A5 and connect its USB cable. The laser stays idle.
2. Find its port with `uv run kerf ports`. Check it is the laser and not another board (unplug it and look again).
3. From the repository root, run:

        uv run python scripts/probe_machine.py --port /dev/ttyUSB0 -o docs/hardware/a5-probe.json

4. Read the JSON before committing it, since `$I` can include a user-set build string.

If the script says the device is not a GRBL board, it sent that device one `$I` line and wrote no file.

The hardware acceptance results (Task 25, [checklist](../specs/001-kerf-laser-app/checklists/hil.md)) will go in
`a5-hil-results.md`.
