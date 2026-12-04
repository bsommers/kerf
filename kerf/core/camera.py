"""Camera calibration models (data-model.md "Camera calibration")."""

from __future__ import annotations

from datetime import datetime
from typing import Annotated, Literal

from pydantic import Field

from kerf.core.document import FiniteFloat, KerfModel

Matrix3 = Annotated[
    list[Annotated[list[FiniteFloat], Field(min_length=3, max_length=3)]],
    Field(min_length=3, max_length=3),
]


class LensCalibration(KerfModel):
    image_w: Annotated[int, Field(gt=0, le=16384)]
    image_h: Annotated[int, Field(gt=0, le=16384)]
    K: Matrix3
    dist: Annotated[list[FiniteFloat], Field(min_length=4, max_length=14)]
    rms_px: Annotated[float, Field(ge=0, allow_inf_nan=False)]


class BedAlignment(KerfModel):
    setup_profile: str
    H: Matrix3  # undistorted pixels -> bed mm
    residual_mm: Annotated[float, Field(ge=0, allow_inf_nan=False)]
    created_at: datetime


class CameraCalibration(KerfModel):
    schema_version: Literal[1] = 1
    camera_key: str
    lens: LensCalibration | None = None
    alignments: dict[str, BedAlignment] = Field(default_factory=dict)
