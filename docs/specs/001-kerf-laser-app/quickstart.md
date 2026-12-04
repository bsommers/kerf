# Quickstart — Spec 001 (how to see it work at each milestone)

```bash
git clone https://github.com/bsommers/kerf.git && cd kerf
uv sync                                   # creates .venv (on disk, not /tmp)
scripts/verify.sh --quick                 # gate
```

| After task | Try this | You should see |
|---|---|---|
| 2 | `uv run python scripts/probe_machine.py --port /dev/ttyUSB0 -o docs/hardware/a5-probe.json` | JSON containing `$30`, `$32`, `$22`, `$100/$101`, the banner (the A5 must be powered, the laser can stay idle) |
| 9 | `uv run kerf gcode tests/golden/rect_cut.kerf -o rect.nc` | G-code starting `G21` `G90` `M5 S0`, ending `M5 S0` |
| 12 | `uv run pytest -m integration -k controller` | a job streamed to FakeGrbl, plus pause, stop and alarm scenarios |
| 15 | `uv run kerf run tests/golden/rect_cut.kerf --port fake:// --confirm-safety` | progress to 100%, exit 0. With `--port /dev/ttyUSB0` on scrap material, **with eyewear on**, it burns |
| 18 | `uv run kerf-gui` | canvas, draw, connect, jog, frame, then run through the start-job wizard |
| 20 | Tools ▸ Rotary setup | R3 calibration wizard; `y_scale` saved to the document |
| 21 | Tools ▸ Camera | lens calibration, then bed alignment for the active setup profile |
| 22 | Tools ▸ Registration | capture 2–3 points; residual shown; preview moves onto the part |
| 23 | Batch window or `kerf batch jobs.kerfbatch.toml --confirm-safety` | operator prompts between copies; `--resume` continues after a failure |

On Linux, add yourself to the serial group once with `sudo usermod -aG dialout $USER`, then log in again.
