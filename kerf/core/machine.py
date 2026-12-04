"""Machine profile models (load/save lives in the config layer)."""

from __future__ import annotations

from typing import Annotated, Literal

from pydantic import Field, field_validator

from kerf.core.document import FiniteFloat, KerfModel, NonNegMM, PosFloat, PosMM

STANDARD_BAUDS: frozenset[int] = frozenset(
    {9600, 19200, 38400, 57600, 115200, 230400, 250000, 460800, 921600}
)


class SetupProfile(KerfModel):
    fixture_id: str | None = None
    camera_alignment: str


class Fixture(KerfModel):
    id: str
    name: str
    w_mm: PosMM
    h_mm: PosMM
    x_mm: FiniteFloat
    y_mm: FiniteFloat
    height_mm: NonNegMM


class RotaryHardware(KerfModel):
    id: str
    name: str
    kind: Literal["roller"] = "roller"
    steps_per_rev: PosFloat
    roller_diameter_mm: PosMM
    needs_columns: bool = False


class MachineProfile(KerfModel):
    schema_version: Literal[1] = 1
    id: str
    name: str
    vendor: str
    model: str
    bed_w_mm: PosMM
    bed_h_mm: PosMM
    display_unit_hint: Literal["mm", "in"] = "mm"
    origin: Literal["front_left", "rear_left", "front_right", "rear_right"] = "front_left"
    s_max: Annotated[int, Field(gt=0)] = 1000
    baud: Annotated[int, Field(gt=0)] = 115200
    rx_buffer: Annotated[int, Field(gt=0)] = 128
    streaming: Literal["char_count", "ping_pong"] = "char_count"
    has_homing: bool = False
    laser_optical_w: PosFloat | None = None
    fire_max_pct: Annotated[float, Field(ge=0, le=5)] = 1.0
    fire_max_s: Annotated[float, Field(ge=0.1, le=30)] = 10.0
    frame_power_pct: Annotated[float, Field(ge=0, le=2)] = 0.0
    air: Literal["manual", "M7", "M8"] = "manual"
    fixtures: list[Fixture] = Field(default_factory=list)
    rotaries: list[RotaryHardware] = Field(default_factory=list)
    setup_profiles: dict[str, SetupProfile] = Field(default_factory=dict)
    probed: dict[int, str] | None = None
    verified: dict[str, bool] = Field(default_factory=dict)

    @field_validator("baud")
    @classmethod
    def _standard_baud(cls, v: int) -> int:
        if v not in STANDARD_BAUDS:
            raise ValueError(f"baud {v} is not a standard rate: {sorted(STANDARD_BAUDS)}")
        return v
