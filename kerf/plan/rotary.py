"""Rotary (roller) helpers: Y scale maths and the calibration test document."""

from __future__ import annotations

import math
from datetime import UTC, datetime
from uuid import UUID

from kerf.core.document import Document, Layer, PathShape

_RATIO_MIN = 0.5
_RATIO_MAX = 2.0
_TEST_ID = UUID("00000000-0000-4000-8000-0000000000a1")
_EPOCH = datetime(2026, 1, 1, tzinfo=UTC)


def initial_y_scale(steps_per_rev: float, roller_d_mm: float, y_steps_per_mm: float) -> float:
    """``y_scale = steps_per_rev / (pi * D_roller * $101)`` (research D6)."""
    if steps_per_rev <= 0 or roller_d_mm <= 0 or y_steps_per_mm <= 0:
        raise ValueError("steps_per_rev, roller diameter and Y steps/mm must be positive")
    return steps_per_rev / (math.pi * roller_d_mm * y_steps_per_mm)


def calibrated_y_scale(current: float, commanded_mm: float, measured_mm: float) -> float:
    """New scale after burning ``commanded_mm`` and measuring ``measured_mm``."""
    if not measured_mm > 0 or not commanded_mm > 0 or not current > 0:
        raise ValueError("current scale, commanded and measured lengths must be positive")
    ratio = commanded_mm / measured_mm
    if not _RATIO_MIN <= ratio <= _RATIO_MAX:
        raise ValueError(
            f"measured {measured_mm:g} mm vs commanded {commanded_mm:g} mm "
            f"is outside the plausible range"
        )
    return current * ratio


def rotary_test_doc(length_mm: float = 100) -> Document:
    """A vertical (Y) line of ``length_mm`` with end ticks, for scale calibration."""
    if not length_mm > 0:
        raise ValueError("length_mm must be positive")
    tick = 5.0
    d = (
        f"M0 0 L0 {length_mm:g} "
        f"M{-tick:g} 0 L{tick:g} 0 "
        f"M{-tick:g} {length_mm:g} L{tick:g} {length_mm:g}"
    )
    layer = Layer.model_validate(
        {
            "id": "rotary-test",
            "name": "Rotary test",
            "color": "#ff0000",
            "mode": "line",
            "settings": {"speed_mm_min": 1000.0, "power_max_pct": 10.0},
        }
    )
    shape = PathShape(id=_TEST_ID, layer_id=layer.id, d=d)
    return Document(
        id=_TEST_ID,
        name="Rotary calibration",
        shapes=[shape],
        layers=[layer],
        created_at=_EPOCH,
        modified_at=_EPOCH,
    )
