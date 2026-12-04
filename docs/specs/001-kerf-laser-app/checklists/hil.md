# HIL acceptance — ATOMSTACK A5 (+ R3, air assist, honeycomb)

Operator present, eye protection rated for ~450 nm on, air assist on, extinguisher nearby, and scrap material only. Record measured values in `docs/hardware/a5-hil-results.md`.

- [ ] Connect: banner + `$$` match `docs/hardware/a5-probe.json`; `$32=1`; `$30` equals the profile's `s_max`
- [ ] Origin corner: jog +X moves the head right, +Y moves it away from the operator (or the profile is updated)
- [ ] Home button disabled when `$22=0`; unlock clears the alarm
- [ ] Frame 100×50 mm with the laser off: corners within ±0.5 mm of a ruler
- [ ] Fire pointer at 1%: visible dot, auto-off at the cap, beam off when the button is released
- [ ] Stop during a fill burn: beam off within 1 s; state READY; no mark continues afterwards
- [ ] Unplug USB during a 2-minute engrave: what does the board do? Note whether it reset → update research.md
- [ ] Air assist: manual prompt appears; if wired to the controller, `M8` switches the pump
- [ ] Cut a 50×50 mm square through 3 mm basswood (passes/speed recorded) → mark the recipe `verified`
- [ ] Test grid 5×5 on plywood: labels legible, squares exact size
- [ ] Honeycomb setup: refocus at +22 mm; fixture outline matches the real table position
- [ ] Camera: lens rms < 1 px; alignment residual ≤ 1.0 mm (flat) and ≤ 1.0 mm (honeycomb)
- [ ] Registration: coaster placed at an angle; 2-point capture; engraving lands within 1 mm
- [ ] R3 on columns: homing disabled; 100 mm commanded line measured; after calibration, within ±0.5 mm; wrap seam aligned
- [ ] Batch of 3 copies with prompts; simulate a failure on copy 2 (stop it); `--resume` runs only the remaining copies
