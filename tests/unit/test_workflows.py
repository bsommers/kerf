"""W-01: material test grid generator."""

# ruff: noqa: PT018

from __future__ import annotations

from pathlib import Path

import pytest

from kerf.app.workflows import frange, make_testgrid
from kerf.core.document import RectShape
from kerf.core.errors import KerfError
from tests.support.timebox import timebox  # noqa: F401  (autouse fixture)


@pytest.mark.case("W-01")
def test_5x5_grid_has_25_squares_with_exact_settings() -> None:
    powers = frange(20, 100, 20)
    speeds = frange(1000, 5000, 1000)
    assert powers == [20, 40, 60, 80, 100] and speeds == [1000, 2000, 3000, 4000, 5000]
    doc = make_testgrid(powers, speeds, cell_mm=10, gap_mm=3)
    squares = [s for s in doc.shapes if isinstance(s, RectShape)]
    assert len(squares) == 25
    layers = {layer.id: layer for layer in doc.layers}
    seen = set()
    for sq in squares:
        st = layers[sq.layer_id].settings
        seen.add((st.power_max_pct, st.speed_mm_min))
        assert (sq.w, sq.h) == (10, 10) and layers[sq.layer_id].mode == "fill"
    assert seen == {(p, s) for p in powers for s in speeds}


@pytest.mark.case("W-01")
def test_labels_live_on_a_separate_low_power_layer() -> None:
    doc = make_testgrid([20, 40], [1000, 2000], cell_mm=8, gap_mm=2)
    label_layers = [layer for layer in doc.layers if layer.id == "labels"]
    assert len(label_layers) == 1
    lab = label_layers[0]
    assert lab.settings.power_max_pct <= 10
    assert max(layer.settings.power_max_pct for layer in doc.layers if layer.id != "labels") > 10
    texts = [s for s in doc.shapes if s.layer_id == "labels"]
    assert len(texts) == 4  # 2 power labels + 2 speed labels
    assert all(s.kind == "text" for s in texts)
    assert not any(isinstance(s, RectShape) and s.layer_id == "labels" for s in doc.shapes)


@pytest.mark.case("W-01")
def test_squares_do_not_overlap_and_grid_plans(tmp_path: Path) -> None:
    from kerf.core.assets import AssetStore
    from kerf.core.config import ConfigStore
    from kerf.plan.job import plan_job

    doc = make_testgrid([50, 100], [1000, 3000], cell_mm=10, gap_mm=3)
    sq = [s for s in doc.shapes if isinstance(s, RectShape)]
    origins = {(s.transform[4], s.transform[5]) for s in sq}
    assert len(origins) == 4
    machine = ConfigStore(tmp_path / "cfg").get_machine("atomstack-a5")
    plan = plan_job(doc, AssetStore(), machine)
    assert plan.bounds is not None and plan.est_seconds > 0


@pytest.mark.case("W-01")
@pytest.mark.parametrize(
    ("text", "want"),
    [("10:100:10", list(range(10, 101, 10))), ("5:5:1", [5]), ("0.1:0.3:0.1", [0.1, 0.2, 0.3])],
)
def test_frange_parses_inclusive_ranges(text: str, want: list[float]) -> None:
    from kerf.app.workflows import parse_range

    assert parse_range(text) == pytest.approx(want)
    assert frange(*[float(x) for x in text.split(":")]) == pytest.approx(want)


@pytest.mark.case("W-01")
@pytest.mark.parametrize("text", ["", "1:2", "a:b:c", "50:10:5", "1:10:0", "1:10:-1", "1:inf:1"])
def test_bad_ranges_are_rejected(text: str) -> None:
    from kerf.app.workflows import parse_range

    with pytest.raises(KerfError):
        parse_range(text)


@pytest.mark.case("W-01")
def test_out_of_domain_values_are_rejected() -> None:
    with pytest.raises(KerfError):
        make_testgrid([0, 150], [1000], cell_mm=10, gap_mm=2)  # power > 100
    with pytest.raises(KerfError):
        make_testgrid([50], [0], cell_mm=10, gap_mm=2)  # speed < 1
    with pytest.raises(KerfError):
        make_testgrid([50], [1000], cell_mm=0, gap_mm=2)
    with pytest.raises(KerfError):
        make_testgrid(list(range(1, 100)), list(range(1000, 1100)), cell_mm=1, gap_mm=1)  # too big
