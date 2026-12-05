"""Qt-free rotary workflow: hardware pre-fill, calibration arithmetic, uncalibrated warning."""

from __future__ import annotations

import math

import pytest

from kerf.app.context import AppContext
from kerf.app.services import JobOptions, check_offline
from kerf.app.workflows import (
    CALIBRATION_LENGTH_MM,
    WorkflowError,
    apply_calibration,
    calibration_document,
    circumference_mm,
    rotary_from_hardware,
    with_object_diameter,
    y_steps_per_mm,
)
from kerf.core.assets import AssetStore
from kerf.core.config import ConfigStore
from kerf.core.machine import MachineProfile
from kerf.plan.rotary import initial_y_scale
from tests.support.appkit import make_ctx


@pytest.fixture
def a5(tmp_path_factory: pytest.TempPathFactory) -> tuple[AppContext, MachineProfile]:
    ctx = make_ctx(tmp_path_factory.mktemp("rot"))
    return ctx, ConfigStore(ctx.config.root).get_machine("atomstack-a5")


def test_rotary_prefill_from_r3_profile(a5: tuple[AppContext, MachineProfile]) -> None:
    _, m = a5
    r3 = m.rotaries[0]
    rot = rotary_from_hardware(m, r3, 50.0)
    assert (rot.steps_per_rev, rot.roller_diameter_mm) == (r3.steps_per_rev, r3.roller_diameter_mm)
    assert rot.object_diameter_mm == 50.0
    assert rot.y_scale == pytest.approx(initial_y_scale(r3.steps_per_rev, 20, y_steps_per_mm(m)))
    assert rot.enabled
    assert not rot.calibrated
    assert circumference_mm(rot) == pytest.approx(math.pi * 50.0)


def test_rotary_probed_y_steps_used(a5: tuple[AppContext, MachineProfile]) -> None:
    _, m = a5
    probed = m.model_copy(update={"probed": {101: "160.000"}})
    assert y_steps_per_mm(probed) == 160.0
    junk = m.model_copy(update={"probed": {101: "abc"}})
    assert y_steps_per_mm(junk) == y_steps_per_mm(m)


def test_rotary_bad_object_diameter_rejected(a5: tuple[AppContext, MachineProfile]) -> None:
    _, m = a5
    rot = rotary_from_hardware(m, m.rotaries[0])
    with pytest.raises(WorkflowError):
        with_object_diameter(rot, 0.0)
    assert with_object_diameter(rot, 75.0).object_diameter_mm == 75.0


@pytest.mark.case("X-02")
def test_rotary_apply_calibration_stores_scale_and_flag(
    a5: tuple[AppContext, MachineProfile],
) -> None:
    _, m = a5
    rot = rotary_from_hardware(m, m.rotaries[0])
    new = apply_calibration(rot, 98.0)
    assert new.calibrated
    assert new.y_scale == pytest.approx(rot.y_scale * CALIBRATION_LENGTH_MM / 98.0)
    assert not rot.calibrated  # the input is untouched
    for bad in (0.0, -3.0, 20.0, 400.0):
        with pytest.raises(WorkflowError):
            apply_calibration(rot, bad)


def test_rotary_calibration_document_is_the_scaled_test_line(
    a5: tuple[AppContext, MachineProfile],
) -> None:
    ctx, m = a5
    rot = rotary_from_hardware(m, m.rotaries[0], enabled=False)
    doc = calibration_document(rot)
    assert doc.rotary is not None
    assert doc.rotary.enabled
    prep = check_offline(ctx, doc, AssetStore(), m, JobOptions())
    assert prep.plan.bounds is not None
    assert prep.plan.bounds.height == pytest.approx(CALIBRATION_LENGTH_MM * rot.y_scale)
    with pytest.raises(WorkflowError):
        calibration_document(rot, 0.0)


@pytest.mark.case("X-03")
def test_rotary_uncalibrated_warning_in_default_preflight(
    a5: tuple[AppContext, MachineProfile],
) -> None:
    ctx, m = a5
    rot = rotary_from_hardware(m, m.rotaries[0])
    doc = calibration_document(rot)
    codes = [i.code for i in check_offline(ctx, doc, AssetStore(), m, JobOptions()).issues]
    assert "ROTARY_UNCALIBRATED" in codes
    done = doc.model_copy(update={"rotary": apply_calibration(rot, 100.0)})
    codes = [i.code for i in check_offline(ctx, done, AssetStore(), m, JobOptions()).issues]
    assert "ROTARY_UNCALIBRATED" not in codes
    off = doc.model_copy(update={"rotary": rot.model_copy(update={"enabled": False})})
    codes = [i.code for i in check_offline(ctx, off, AssetStore(), m, JobOptions()).issues]
    assert "ROTARY_UNCALIBRATED" not in codes
