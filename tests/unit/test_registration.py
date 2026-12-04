"""Unit tests for kerf.registration.fit (K-01 .. K-03)."""

from __future__ import annotations

import math

import numpy as np
import pytest
from hypothesis import assume, given
from hypothesis import strategies as st

from kerf.core.errors import KerfError
from kerf.core.geometry import Affine, Pt, apply, rotate_deg
from kerf.registration.fit import RegistrationError, fit_points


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
