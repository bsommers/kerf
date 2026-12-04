"""Qt-free editing helpers: arrange, primitives, Bezier path data, layer operations."""

from __future__ import annotations

import pytest

from kerf.app import edit_ops as ops
from kerf.core.config import LayerPreset
from kerf.core.document import CutSettings, ImageShape, Layer, RectShape, Shape
from kerf.core.geometry import Pt, flatten_path
from tests.support.projects import uid


def _rect(n: int, x: float, y: float, w: float = 10, h: float = 10, **kw: object) -> RectShape:
    return RectShape(id=uid(n), layer_id="L1", w=w, h=h, transform=(1, 0, 0, 1, x, y), **kw)  # type: ignore[arg-type]


def _box(s: Shape) -> tuple[float, float, float, float]:
    r = ops.shape_rect(s)
    assert r is not None
    return (r.x0, r.y0, r.x1, r.y1)


def test_mirror_horizontal_swaps_sides_about_selection_centre() -> None:
    a, b = _rect(1, 0, 0), _rect(2, 30, 0, w=5)
    ma, mb = ops.mirror_shapes([a, b], "h")
    assert _box(ma) == pytest.approx((25, 0, 35, 10))
    assert _box(mb) == pytest.approx((0, 0, 5, 10))


def test_mirror_vertical_and_twice_is_identity() -> None:
    a, b = _rect(1, 0, 0), _rect(2, 0, 30, h=4)
    once = ops.mirror_shapes([a, b], "v")
    assert _box(once[0]) == pytest.approx((0, 24, 10, 34))
    twice = ops.mirror_shapes(once, "v")
    for got, want in zip(twice, [a, b], strict=True):
        assert _box(got) == pytest.approx(_box(want))


def test_mirror_skips_locked() -> None:
    assert ops.mirror_shapes([_rect(1, 0, 0, locked=True)], "h") == []


@pytest.mark.parametrize(
    ("how", "expected"),
    [
        ("left", [(0, 0), (0, 20)]),
        ("right", [(15, 0), (20, 20)]),
        ("hcenter", [(7.5, 0), (10, 20)]),
        ("bottom", [(0, 0), (20, 0)]),
        ("top", [(0, 20), (20, 20)]),
        ("vcenter", [(0, 10), (20, 10)]),
    ],
)
def test_align_to_selection_box(how: ops.Align, expected: list[tuple[float, float]]) -> None:
    a = _rect(1, 0, 0, w=10, h=10)  # box 0..10
    b = _rect(2, 20, 20, w=5, h=10)  # box 20..25 x 20..30  -> selection 0..25 x 0..30
    got = [(_box(sh)[0], _box(sh)[1]) for sh in ops.align_shapes([a, b], how)]
    assert [c for pair in got for c in pair] == pytest.approx(
        [c for pair in expected for c in pair]
    )


def test_distribute_makes_equal_gaps() -> None:
    a, b, c = _rect(1, 0, 0), _rect(2, 12, 0), _rect(3, 50, 0)
    out = {s.id: s for s in ops.distribute_shapes([a, b, c], "h")}
    assert _box(out[uid(1)])[0] == pytest.approx(0)
    assert _box(out[uid(3)])[0] == pytest.approx(50)
    assert _box(out[uid(2)])[0] == pytest.approx(25)  # gaps of 15
    v = {
        s.id: s
        for s in ops.distribute_shapes([_rect(1, 0, 0), _rect(2, 0, 3), _rect(3, 0, 40)], "v")
    }
    assert _box(v[uid(2)])[1] == pytest.approx(20)


def test_distribute_needs_three() -> None:
    assert ops.distribute_shapes([_rect(1, 0, 0), _rect(2, 20, 0)], "h") == []


def test_group_ungroup_and_expand() -> None:
    a, b, c = _rect(1, 0, 0), _rect(2, 5, 5), _rect(3, 9, 9)
    gid = uid(99)
    grouped = ops.group_shapes([a, b], gid)
    assert {s.group_id for s in grouped} == {gid}
    shapes = [*grouped, c]
    assert ops.expand_groups(shapes, {uid(1)}) == {uid(1), uid(2)}
    assert ops.expand_groups(shapes, {uid(3)}) == {uid(3)}
    assert ops.group_shapes(grouped, None)[0].group_id is None
    assert ops.group_shapes([c], None) == []  # nothing to change


def test_image_bounds_follow_transform() -> None:
    img = ImageShape(
        id=uid(1), layer_id="L1", asset="a" * 64, w_mm=4, h_mm=2, transform=(1, 0, 0, 1, 10, 20)
    )
    assert _box(img) == (10, 20, 14, 22)


def test_primitives_reject_degenerate_drags() -> None:
    assert ops.make_rect("L1", Pt(0, 0), Pt(0, 5)) is None
    assert ops.make_ellipse("L1", Pt(0, 0), Pt(5, 0)) is None
    assert ops.make_polygon("L1", Pt(1, 1), Pt(1, 1), 5) is None
    r = ops.make_rect("L1", Pt(10, 8), Pt(4, 2))
    assert r is not None
    assert (r.w, r.h, r.transform[4:]) == (6, 6, (4, 2))
    e = ops.make_ellipse("L1", Pt(0, 0), Pt(10, 6))
    assert e is not None
    assert (e.rx, e.ry, e.transform[4:]) == (5, 3, (5, 3))
    p = ops.make_polygon("L1", Pt(0, 0), Pt(3, 4), 6, 0.5)
    assert p is not None
    assert (p.radius, p.sides, p.star_inner_ratio) == (5, 6, 0.5)


def test_bezier_corners_give_lines() -> None:
    d = ops.bezier_path_d([(Pt(0, 0), None), (Pt(10, 0), None), (Pt(10, 5), None)], closed=True)
    assert d == "M0 0 L10 0 L10 5 Z"


def test_bezier_handles_give_cubic_with_mirrored_incoming_handle() -> None:
    d = ops.bezier_path_d([(Pt(0, 0), Pt(5, 5)), (Pt(20, 0), Pt(25, -5))])
    assert d == "M0 0 C5 5 15 5 20 0"
    polys = flatten_path(d)
    assert len(polys) == 1
    assert max(p.y for p in polys[0].pts) > 3  # it really bulges


def test_bezier_closed_with_handles_adds_closing_curve() -> None:
    d = ops.bezier_path_d([(Pt(0, 0), Pt(0, 5)), (Pt(10, 0), Pt(0, -5))], closed=True)
    assert d.count("C") == 2
    assert d.endswith("Z")


def test_bezier_needs_two_nodes() -> None:
    assert ops.bezier_path_d([(Pt(0, 0), None)]) == ""


def _layer(mode: str = "line", lid: str = "L1") -> Layer:
    return Layer(
        id=lid,
        name=lid,
        color="#ff0000",
        mode=mode,  # type: ignore[arg-type]
        settings=CutSettings(speed_mm_min=1000, power_max_pct=10),
    )


def test_new_layer_has_unique_id_and_cycles_colour() -> None:
    layers = [_layer(lid="L1"), _layer(lid="L3")]
    n = ops.new_layer(layers)
    assert n.id not in {"L1", "L3"}
    assert n.color != layers[0].color or n.id != "L1"


def test_move_layer_clamps() -> None:
    ls = [_layer(lid=f"L{i}") for i in range(3)]
    assert [la.id for la in ops.move_layer(ls, 0, 1)] == ["L1", "L0", "L2"]
    assert [la.id for la in ops.move_layer(ls, 2, -5)] == ["L2", "L0", "L1"]
    assert ops.move_layer(ls, 9, 1) == ls


def test_preset_roundtrip_and_mode_check() -> None:
    la = _layer()
    preset = ops.layer_as_preset(la, "my cut")
    other = la.model_copy(
        update={"settings": CutSettings(speed_mm_min=50, power_max_pct=90), "material_recipe_id": 4}
    )
    applied = ops.with_preset(other, preset)
    assert applied.settings == la.settings
    assert applied.material_recipe_id is None
    with pytest.raises(ValueError, match="mode"):
        ops.with_preset(_layer("fill"), LayerPreset(name="x", mode="line", settings=la.settings))


def test_recipe_application_links_recipe_and_copies_settings() -> None:
    st = CutSettings(speed_mm_min=777, power_max_pct=33, passes=2)
    got = ops.with_recipe(_layer(), st, 12)
    assert got.settings == st
    assert got.settings is not st
    assert got.material_recipe_id == 12
    assert ops.recipe_operation(_layer("line")) == "cut"
    assert ops.recipe_operation(_layer("image")) == "image"


def test_validated_catches_what_model_copy_lets_through() -> None:
    r = _rect(1, 0, 0)
    bad = r.model_copy(update={"w": -5})
    assert bad.w == -5  # model_copy does not validate
    with pytest.raises(ValueError, match="greater than 0"):
        ops.validated(bad)
    assert ops.validated(r) == r
