"""R-06: raster planning of 200x200 mm at 0.1 mm interval stays within time and memory budget."""

from __future__ import annotations

import sys
import time
import tracemalloc

import numpy as np
import pytest

from kerf.core.document import CutSettings
from kerf.plan.raster import plan_raster

ID = (1.0, 0.0, 0.0, 1.0, 0.0, 0.0)


@pytest.mark.case("R-06")
@pytest.mark.parametrize("mode", ["floyd_steinberg", "jarvis"])
def test_raster_200mm_memory_and_time(mode: str, capsys: pytest.CaptureFixture[str]) -> None:
    n = 2000
    yy, xx = np.mgrid[0:n, 0:n]
    img = ((xx * 255 // n + yy * 255 // n) // 2).astype(np.uint8)
    st = CutSettings.model_validate(
        {"speed_mm_min": 6000, "power_max_pct": 50, "line_interval_mm": 0.1, "dither": mode}
    )
    tracemalloc.start()
    t0 = time.perf_counter()
    rr = plan_raster(img, ID, 200.0, 200.0, st)
    rows = runs = 0
    for row in rr.rows():
        rows += 1
        runs += len(row.x0)
    dt = time.perf_counter() - t0
    _, peak = tracemalloc.get_traced_memory()
    tracemalloc.stop()
    msg = f"R-06 {mode}: {dt:.2f} s, tracemalloc peak {peak / 1e6:.0f} MB, rows={rows} runs={runs}"
    if sys.platform != "win32":
        import resource

        msg += f", maxrss {resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024:.0f} MB"
    with capsys.disabled():
        print("\n" + msg)
    assert rows > 1900
    assert peak < 400e6
    assert dt < 15.0
