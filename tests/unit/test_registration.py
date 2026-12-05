"""Unit tests for kerf.registration.fit (K-01 .. K-03)."""

from __future__ import annotations

import json
import math
from datetime import UTC, datetime
from pathlib import Path

import numpy as np
import pytest
from hypothesis import assume, given
from hypothesis import strategies as st

from kerf.app.registration_flow import (
    RegistrationDraft,
    clear_registration,
    pixel_to_bed,
    shape_vertices,
    snap_to_vertex,
)
from kerf.core.camera import BedAlignment, CameraCalibration
from kerf.core.errors import KerfError
from kerf.core.geometry import Affine, Pt, apply, rotate_deg
from kerf.registration.fit import RegistrationError, fit_points
from kerf.registration.points import (
    MAX_FILE_BYTES,
    MAX_POINTS,
    dump_points,
    parse_points,
    read_points,
)
from tests.support.appkit import simple_doc


def _rigid(deg: float, dx: float, dy: float) -> Affine:
    m, b, c, d, _, _ = rotate_deg(deg)
    return (m, b, c, d, dx, dy)


def _close_affine(a: Affine, b: Affine, eps: float) -> bool:
    return all(abs(x - y) <= eps for x, y in zip(a, b, strict=True))


@pytest.mark.case("K-01")
def test_one_point_gives_translate() -> None:
    fit = fit_points([Pt(1.0, 2.0)], [Pt(6.0, 9.0)])
    assert fit.mode == "translate"
    assert _close_affine(fit.transform, (1.0, 0.0, 0.0, 1.0, 5.0, 7.0), 1e-12)
    assert fit.residual_rms_mm == pytest.approx(0.0, abs=1e-12)
    assert fit.max_err_mm == pytest.approx(0.0, abs=1e-12)


@pytest.mark.case("K-01")
def test_two_points_recover_30_degrees_plus_offset_exactly() -> None:
    truth = _rigid(30.0, 3.0, -4.0)
    design = [Pt(0.0, 0.0), Pt(10.0, 0.0)]
    machine = [apply(truth, p) for p in design]
    fit = fit_points(design, machine)
    assert fit.mode == "rigid"
    assert _close_affine(fit.transform, truth, 1e-9)
    assert fit.residual_rms_mm == pytest.approx(0.0, abs=1e-9)
    assert fit.max_err_mm == pytest.approx(0.0, abs=1e-9)


@pytest.mark.case("K-01")
def test_noisy_points_residual_matches_noise_sigma() -> None:
    sigma = 0.05
    rng = np.random.default_rng(20260)
    truth = _rigid(-12.5, 40.0, 25.0)
    design = [Pt(float(x), float(y)) for x, y in rng.uniform(-100.0, 100.0, size=(40, 2))]
    noise = rng.normal(0.0, sigma, size=(40, 2))
    machine = [
        Pt(p.x + float(nx), p.y + float(ny))
        for p, (nx, ny) in zip((apply(truth, q) for q in design), noise, strict=True)
    ]
    fit = fit_points(design, machine)
    assert fit.mode == "rigid"
    assert abs(fit.residual_rms_mm - sigma) <= 3 * sigma
    assert fit.max_err_mm >= fit.residual_rms_mm


@pytest.mark.case("K-02")
def test_empty_input_is_rejected() -> None:
    with pytest.raises(RegistrationError) as exc:
        fit_points([], [])
    assert exc.value.reason == "empty"
    assert isinstance(exc.value, KerfError)
    assert isinstance(exc.value, ValueError)


@pytest.mark.case("K-02")
def test_length_mismatch_is_rejected() -> None:
    with pytest.raises(RegistrationError) as exc:
        fit_points([Pt(0.0, 0.0), Pt(1.0, 0.0)], [Pt(0.0, 0.0)])
    assert exc.value.reason == "length_mismatch"


@pytest.mark.case("K-02")
def test_coincident_design_points_are_rejected() -> None:
    with pytest.raises(RegistrationError) as exc:
        fit_points([Pt(0.0, 0.0), Pt(0.2, 0.0)], [Pt(0.0, 0.0), Pt(10.0, 0.0)])
    assert exc.value.reason == "coincident_design"


@pytest.mark.case("K-02")
def test_coincident_machine_points_are_rejected() -> None:
    with pytest.raises(RegistrationError) as exc:
        fit_points([Pt(0.0, 0.0), Pt(10.0, 0.0)], [Pt(5.0, 5.0), Pt(5.0, 5.3)])
    assert exc.value.reason == "coincident_machine"


@pytest.mark.case("K-02")
def test_points_exactly_half_mm_apart_are_accepted() -> None:
    fit = fit_points([Pt(0.0, 0.0), Pt(0.5, 0.0)], [Pt(0.0, 0.0), Pt(0.5, 0.0)])
    assert fit.mode == "rigid"


@pytest.mark.case("K-02")
def test_non_finite_values_are_rejected() -> None:
    with pytest.raises(RegistrationError) as exc:
        fit_points([Pt(math.nan, 0.0), Pt(1.0, 0.0)], [Pt(0.0, 0.0), Pt(1.0, 0.0)])
    assert exc.value.reason == "non_finite"
    with pytest.raises(RegistrationError) as exc2:
        fit_points([Pt(0.0, 0.0), Pt(1.0, 0.0)], [Pt(0.0, math.inf), Pt(1.0, 0.0)])
    assert exc2.value.reason == "non_finite"


@pytest.mark.case("K-02")
def test_similarity_scale_outside_bounds_is_rejected() -> None:
    design = [Pt(0.0, 0.0), Pt(10.0, 0.0), Pt(0.0, 10.0)]
    machine = [Pt(p.x * 1.5, p.y * 1.5) for p in design]
    with pytest.raises(RegistrationError) as exc:
        fit_points(design, machine, mode="similarity")
    assert exc.value.reason == "scale_out_of_bounds"


@pytest.mark.case("K-02")
def test_similarity_scale_inside_custom_bounds_is_accepted() -> None:
    design = [Pt(0.0, 0.0), Pt(10.0, 0.0), Pt(0.0, 10.0)]
    machine = [Pt(p.x * 1.05, p.y * 1.05) for p in design]
    fit = fit_points(design, machine, mode="similarity")
    assert fit.mode == "similarity"
    assert fit.transform[0] == pytest.approx(1.05, abs=1e-9)
    with pytest.raises(RegistrationError) as exc:
        fit_points(design, machine, mode="similarity", scale_bounds=(1.1, 1.2))
    assert exc.value.reason == "scale_out_of_bounds"


@pytest.mark.case("K-02")
def test_three_collinear_points_are_accepted() -> None:
    design = [Pt(0.0, 0.0), Pt(10.0, 0.0), Pt(20.0, 0.0)]
    truth = _rigid(15.0, 2.0, 3.0)
    machine = [apply(truth, p) for p in design]
    fit = fit_points(design, machine, mode="similarity")
    assert fit.mode == "similarity"
    assert fit.residual_rms_mm == pytest.approx(0.0, abs=1e-9)
    for p, m in zip(design, machine, strict=True):
        q = apply(fit.transform, p)
        assert q.x == pytest.approx(m.x, abs=1e-9)
        assert q.y == pytest.approx(m.y, abs=1e-9)


@pytest.mark.case("K-02")
def test_mirrored_point_set_does_not_produce_reflection() -> None:
    design = [Pt(0.0, 0.0), Pt(10.0, 0.0), Pt(0.0, 5.0), Pt(7.0, 9.0)]
    machine = [Pt(-p.x, p.y) for p in design]
    fit = fit_points(design, machine)
    a, b, c, d, _, _ = fit.transform
    assert a * d - b * c == pytest.approx(1.0, abs=1e-9)
    # A reflection cannot map these points exactly, so the residual must be non-zero.
    assert fit.residual_rms_mm > 1.0


@pytest.mark.case("K-03")
@given(
    deg=st.floats(-179.0, 179.0),
    dx=st.floats(-500.0, 500.0),
    dy=st.floats(-500.0, 500.0),
    pts=st.lists(
        st.tuples(st.floats(-100.0, 100.0), st.floats(-100.0, 100.0)),
        min_size=3,
        max_size=10,
        unique=True,
    ),
)
def test_fit_recovers_random_rigid_transform(
    deg: float, dx: float, dy: float, pts: list[tuple[float, float]]
) -> None:
    design = [Pt(x, y) for x, y in pts]
    centered = np.array([[p.x, p.y] for p in design])
    centered -= centered.mean(axis=0)
    assume(np.linalg.svd(centered, compute_uv=False)[-1] > 5.0)
    assume(
        all(math.dist((p.x, p.y), (q.x, q.y)) >= 1.0 for p in design for q in design if p is not q)
    )
    truth = _rigid(deg, dx, dy)
    machine = [apply(truth, p) for p in design]
    fit = fit_points(design, machine)
    assert fit.mode == "rigid"
    assert _close_affine(fit.transform, truth, 1e-6)


# ------------------------------------------------------------------ points file (hostile input)


@pytest.mark.case("K-02")
@pytest.mark.parametrize(
    ("text", "reason"),
    [
        ("", "bad_json"),
        ("{not json", "bad_json"),
        ("[" * 100000, "bad_json"),
        ("[]", "bad_shape"),
        ("null", "bad_shape"),
        ('{"design": [[0,0]]}', "bad_shape"),
        ('{"design": [[0,0]], "machine": [[1,1]], "extra": 1}', "bad_shape"),
        ('{"design": "ab", "machine": "cd"}', "bad_shape"),
        ('{"design": [[0,0,0]], "machine": [[1,1]]}', "bad_shape"),
        ('{"design": [[0]], "machine": [[1,1]]}', "bad_shape"),
        ('{"design": [{"x":0,"y":0}], "machine": [[1,1]]}', "bad_shape"),
        ('{"design": [["0","0"]], "machine": [[1,1]]}', "bad_shape"),
        ('{"design": [[true,false]], "machine": [[1,1]]}', "bad_shape"),
        ('{"design": [[NaN,0]], "machine": [[1,1]]}', "non_finite"),
        ('{"design": [[0,0]], "machine": [[Infinity,1]]}', "non_finite"),
        ('{"design": [[1e999,0]], "machine": [[1,1]]}', "non_finite"),
        ('{"design": [[0,0]], "machine": [[1,1]], "mode": "affine"}', "bad_mode"),
        ('{"design": [[0,0]], "machine": [[1,1]], "mode": ["rigid"]}', "bad_mode"),
        ('{"design": [[0,0]], "machine": [[1,1]], "mode": 3}', "bad_mode"),
    ],
)
def test_parse_points_rejects_hostile_input(text: str, reason: str) -> None:
    with pytest.raises(RegistrationError) as ei:
        parse_points(text)
    assert ei.value.reason == reason


@pytest.mark.case("K-02")
def test_parse_points_caps_point_count_before_the_quadratic_check() -> None:
    pts = [[i * 10.0, 0.0] for i in range(MAX_POINTS + 1)]
    with pytest.raises(RegistrationError) as ei:
        parse_points(json.dumps({"design": pts, "machine": pts}))
    assert ei.value.reason == "too_many_points"
    ok = pts[:MAX_POINTS]
    design, machine, mode = parse_points(json.dumps({"design": ok, "machine": ok}))
    assert len(design) == len(machine) == MAX_POINTS
    assert mode is None


@pytest.mark.case("K-02")
def test_read_points_rejects_huge_missing_and_binary_files(tmp_path: Path) -> None:
    huge = tmp_path / "huge.json"
    huge.write_text(" " * (MAX_FILE_BYTES + 10) + '{"design": [], "machine": []}')
    with pytest.raises(RegistrationError) as ei:
        read_points(huge)
    assert ei.value.reason == "too_large"
    with pytest.raises(RegistrationError) as ei:
        read_points(tmp_path / "missing.json")
    assert ei.value.reason == "unreadable"
    with pytest.raises(RegistrationError) as ei:
        read_points(tmp_path)  # a directory
    assert ei.value.reason == "unreadable"
    binary = tmp_path / "b.json"
    binary.write_bytes(b"\xff\xfe\x00\x00")
    with pytest.raises(RegistrationError) as ei:
        read_points(binary)
    assert ei.value.reason == "bad_json"


@pytest.mark.case("K-01")
def test_dump_points_round_trips(tmp_path: Path) -> None:
    d = [Pt(0.0, 0.0), Pt(10.0, 0.0)]
    m = [Pt(1.0, 2.0), Pt(11.0, 2.0)]
    path = tmp_path / "p.json"
    path.write_text(dump_points(d, m, "rigid"))
    assert read_points(path) == (d, m, "rigid")


# ------------------------------------------------------------------ Qt-free dialog logic


@pytest.mark.case("K-01")
def test_shape_vertices_apply_the_shape_transform_and_snap() -> None:
    verts = shape_vertices(simple_doc().shapes)  # rect 20x10 placed at (50, 50)
    assert {(round(v.x), round(v.y)) for v in verts} == {(50, 50), (70, 50), (70, 60), (50, 60)}
    snapped, hit = snap_to_vertex(Pt(70.4, 59.5), verts)
    assert hit
    assert (snapped.x, snapped.y) == (70.0, 60.0)
    far, hit = snap_to_vertex(Pt(60.0, 55.0), verts)
    assert not hit
    assert far == Pt(60.0, 55.0)


def _cal(h: list[list[float]]) -> CameraCalibration:
    al = BedAlignment(setup_profile="flat", H=h, residual_mm=0.2, created_at=datetime.now(UTC))
    return CameraCalibration(camera_key="c", alignments={"flat": al})


@pytest.mark.case("K-01")
def test_pixel_to_bed_uses_the_alignment() -> None:
    cal = _cal([[0.5, 0.0, 10.0], [0.0, 0.5, 20.0], [0.0, 0.0, 1.0]])
    p = pixel_to_bed(cal, "flat", Pt(100.0, 100.0))
    assert (p.x, p.y) == pytest.approx((60.0, 70.0))
    with pytest.raises(KerfError):
        pixel_to_bed(cal, "rotary", Pt(1.0, 1.0))
    with pytest.raises(KerfError):
        pixel_to_bed(cal, "flat", Pt(float("nan"), 1.0))


@pytest.mark.case("K-02")
def test_draft_needs_a_solve_and_rejects_bad_captures() -> None:
    draft = RegistrationDraft()
    draft.add(Pt(0.0, 0.0), Pt(5.0, 5.0), Pt(1.0, 1.0))
    with pytest.raises(RegistrationError) as ei:
        draft.apply(simple_doc())
    assert ei.value.reason == "not_solved"
    with pytest.raises(RegistrationError) as ei:
        draft.add(Pt(10.0, 0.0), Pt(15.0, 5.0), Pt(2.0, 1.0))  # work offset moved
    assert ei.value.reason == "offset_changed"
    with pytest.raises(RegistrationError) as ei:
        draft.add(Pt(float("nan"), 0.0), Pt(1.0, 1.0))
    assert ei.value.reason == "non_finite"
    draft.add(Pt(10.0, 0.0), Pt(15.0, 5.0), Pt(1.0, 1.0))
    draft.solve()
    draft.remove_last()  # invalidates the fit
    with pytest.raises(RegistrationError):
        draft.apply(simple_doc())


@pytest.mark.case("K-01")
def test_draft_apply_sets_registration_and_wco_and_clear_removes_them() -> None:
    truth = _rigid(30.0, 3.0, -4.0)
    draft = RegistrationDraft()
    for p in (Pt(50.0, 50.0), Pt(70.0, 50.0), Pt(70.0, 60.0)):
        draft.add(p, apply(truth, p), Pt(0.0, 0.0))
    fit = draft.solve()
    assert fit.residual_rms_mm < 1e-9
    doc = draft.apply(simple_doc())
    assert doc.job.registration is not None
    assert _close_affine(doc.job.registration, truth, 1e-9)
    assert doc.job.registration_wco == (0.0, 0.0)
    assert simple_doc().job.registration is None  # the original is untouched
    cleared = clear_registration(doc)
    assert cleared.job.registration is None
    assert cleared.job.registration_wco is None
