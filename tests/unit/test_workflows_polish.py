"""Interval test, engrave-then-cut ordering and merging generated layers (Task 23)."""

# ruff: noqa: PT018

from __future__ import annotations

from typing import Any

import pytest

from kerf.app.workflows import (
    WorkflowError,
    engrave_then_cut,
    make_interval_test,
    make_testgrid,
    merge_generated,
)
from kerf.core.document import CutSettings, Layer
from tests.support.appkit import simple_doc


@pytest.mark.case("W-01")
def test_interval_test_has_one_fill_layer_per_interval() -> None:
    doc = make_interval_test([0.05, 0.1, 0.2], 3000, 30, 10, 3)
    fills = [la for la in doc.layers if la.mode == "fill"]
    assert [la.settings.line_interval_mm for la in fills] == [0.05, 0.1, 0.2]
    assert all(la.settings.speed_mm_min == 3000 and la.settings.power_max_pct == 30 for la in fills)
    rects = [s for s in doc.shapes if s.kind == "rect"]
    assert len(rects) == 3 and {s.layer_id for s in rects} == {la.id for la in fills}
    xs = [s.transform[4] for s in rects]
    assert xs == sorted(xs) and xs[1] - xs[0] == pytest.approx(13)


@pytest.mark.case("W-01")
@pytest.mark.parametrize(
    "args",
    [
        ([], 3000, 30, 10, 3),
        ([0.1], 0, 30, 10, 3),
        ([0.001], 3000, 30, 10, 3),
        ([0.1], 3000, 130, 10, 3),
        ([0.1], 3000, 30, 0, 3),
        ([0.1], 3000, 30, 10, -1),
    ],
)
def test_interval_test_rejects_bad_values(args: Any) -> None:
    with pytest.raises(WorkflowError):
        make_interval_test(*args)


def _layer(lid: str, mode: str) -> Layer:
    return Layer(
        id=lid,
        name=lid,
        color="#112233",
        mode=mode,  # type: ignore[arg-type]
        settings=CutSettings(speed_mm_min=1000, power_max_pct=10),
    )


@pytest.mark.case("W-01")
def test_engrave_then_cut_puts_line_layers_last_and_is_stable() -> None:
    layers = [_layer("cut1", "line"), _layer("e1", "fill"), _layer("cut2", "line")]
    layers.append(_layer("img", "image"))
    doc = simple_doc().model_copy(update={"layers": layers, "shapes": []})
    out = engrave_then_cut(doc)
    assert [la.id for la in out.layers] == ["e1", "img", "cut1", "cut2"]
    assert engrave_then_cut(out) is out  # already ordered: unchanged object


@pytest.mark.case("W-01")
def test_merge_renames_colliding_layers_and_follows_with_shapes() -> None:
    existing = make_testgrid([10, 20], [1000], 5, 1)
    generated = make_testgrid([10, 20], [1000], 5, 1)
    layers, shapes = merge_generated(existing, generated, 5.0, 7.0)
    taken = {la.id for la in existing.layers}
    assert not ({la.id for la in layers} & taken)
    assert {s.layer_id for s in shapes} <= {la.id for la in layers}
    assert not ({s.id for s in shapes} & {s.id for s in existing.shapes})
    first = generated.shapes[0].transform
    assert shapes[0].transform[4] == pytest.approx(first[4] + 5.0)
    assert shapes[0].transform[5] == pytest.approx(first[5] + 7.0)
    both = existing.model_copy(
        update={"layers": [*existing.layers, *layers], "shapes": [*existing.shapes, *shapes]}
    )
    assert len({la.id for la in both.layers}) == len(both.layers)
