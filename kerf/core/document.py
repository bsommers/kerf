"""Document model: shapes, layers and job settings (pydantic v2, strict about unknown keys)."""

from __future__ import annotations

from datetime import datetime
from typing import Annotated, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, model_validator

from kerf.core.errors import PathSyntaxError
from kerf.core.geometry import IDENTITY, flatten_path

FiniteFloat = Annotated[float, Field(allow_inf_nan=False)]
PosFloat = Annotated[float, Field(gt=0, allow_inf_nan=False)]
PosMM = PosFloat
NonNegMM = Annotated[float, Field(ge=0, allow_inf_nan=False)]
Sha256Hex = Annotated[str, StringConstraints(pattern=r"^[0-9a-f]{64}$")]
HexColor = Annotated[str, StringConstraints(pattern=r"^#[0-9a-fA-F]{6}$")]
AffineT = tuple[FiniteFloat, FiniteFloat, FiniteFloat, FiniteFloat, FiniteFloat, FiniteFloat]

SCHEMA_VERSION = 1


class KerfModel(BaseModel):
    model_config = ConfigDict(extra="forbid")


class ShapeBase(KerfModel):
    id: UUID
    layer_id: str
    transform: AffineT = IDENTITY
    locked: bool = False
    group_id: UUID | None = None


class RectShape(ShapeBase):
    kind: Literal["rect"] = "rect"
    w: PosMM
    h: PosMM
    corner_radius: NonNegMM = 0.0


class EllipseShape(ShapeBase):
    kind: Literal["ellipse"] = "ellipse"
    rx: PosMM
    ry: PosMM


class PolygonShape(ShapeBase):
    kind: Literal["polygon"] = "polygon"
    sides: Annotated[int, Field(ge=3, le=64)]
    radius: PosMM
    star_inner_ratio: Annotated[float, Field(gt=0, lt=1)] | None = None


class PathShape(ShapeBase):
    kind: Literal["path"] = "path"
    d: str


class TextShape(ShapeBase):
    kind: Literal["text"] = "text"
    text: str
    font_family: str
    font_style: str
    size_mm: PosMM
    align: Literal["left", "center", "right"]
    outline_d: str


class ImageShape(ShapeBase):
    kind: Literal["image"] = "image"
    asset: Sha256Hex
    w_mm: PosMM
    h_mm: PosMM


Shape = Annotated[
    RectShape | EllipseShape | PolygonShape | PathShape | TextShape | ImageShape,
    Field(discriminator="kind"),
]


class CutSettings(KerfModel):
    speed_mm_min: Annotated[float, Field(ge=1, le=60000)]
    power_max_pct: Annotated[float, Field(ge=0, le=100)]
    power_min_pct: Annotated[float, Field(ge=0, le=100)] = 0.0
    passes: Annotated[int, Field(ge=1, le=100)] = 1
    air_assist: bool = False
    laser_on: Literal["M4", "M3"] = "M4"
    kerf_offset_mm: Annotated[float, Field(ge=-5, le=5)] = 0.0
    line_interval_mm: Annotated[float, Field(ge=0.01, le=5)] = 0.1
    angle_deg: Annotated[float, Field(ge=0, lt=180)] = 0.0
    bidirectional: bool = True
    overscan_mm: Annotated[float, Field(ge=0, le=50)] = 2.5
    dither: Literal["threshold", "floyd_steinberg", "jarvis", "grayscale"] = "floyd_steinberg"
    negative: bool = False
    threshold: Annotated[int, Field(ge=0, le=255)] = 128

    @model_validator(mode="after")
    def _power_order(self) -> CutSettings:
        if self.power_min_pct > self.power_max_pct:
            raise ValueError(
                f"power_min_pct ({self.power_min_pct}) must not exceed "
                f"power_max_pct ({self.power_max_pct})"
            )
        return self


class Layer(KerfModel):
    id: str
    name: str
    color: HexColor
    mode: Literal["line", "fill", "image"]
    output: bool = True
    settings: CutSettings
    material_recipe_id: int | None = None


class JobSettings(KerfModel):
    origin_mode: Literal["absolute", "user_origin", "current_position"] = "absolute"
    anchor: Literal["tl", "tc", "tr", "ml", "mc", "mr", "bl", "bc", "br"] = "bl"
    registration: AffineT | None = None
    registration_wco: tuple[FiniteFloat, FiniteFloat] | None = None
    optimize_order: bool = True
    inner_first: bool = True


class RotarySettings(KerfModel):
    enabled: bool
    kind: Literal["roller"] = "roller"
    axis: Literal["Y"] = "Y"
    steps_per_rev: PosFloat
    roller_diameter_mm: PosMM
    object_diameter_mm: PosMM
    y_scale: PosFloat
    y_invert: bool = False
    calibrated: bool = False


class Document(KerfModel):
    schema_version: Literal[1] = 1
    id: UUID
    name: str
    shapes: list[Shape] = Field(default_factory=list)
    layers: list[Layer] = Field(default_factory=list)
    job: JobSettings = Field(default_factory=JobSettings)
    rotary: RotarySettings | None = None
    created_at: datetime
    modified_at: datetime

    @model_validator(mode="after")
    def _cross_checks(self) -> Document:
        layer_ids: set[str] = set()
        for i, layer in enumerate(self.layers):
            if layer.id in layer_ids:
                raise ValueError(f"layers[{i}].id: duplicate layer id {layer.id!r}")
            layer_ids.add(layer.id)
        shape_ids: set[UUID] = set()
        for i, shape in enumerate(self.shapes):
            if shape.id in shape_ids:
                raise ValueError(f"shapes[{i}].id: duplicate shape id {shape.id}")
            shape_ids.add(shape.id)
            if shape.layer_id not in layer_ids:
                raise ValueError(f"shapes[{i}].layer_id: unknown layer {shape.layer_id!r}")
            field = {"path": "d", "text": "outline_d"}.get(shape.kind)
            if field is not None:
                try:
                    flatten_path(getattr(shape, field))
                except PathSyntaxError as exc:
                    raise ValueError(f"shapes[{i}].{field}: {exc}") from exc
        return self

    def image_assets(self) -> list[str]:
        """Sorted unique asset hashes referenced by ImageShapes."""
        return sorted({s.asset for s in self.shapes if isinstance(s, ImageShape)})
