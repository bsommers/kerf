"""Builders shared by project-file tests."""

from __future__ import annotations

import io
import struct
import zlib
from datetime import UTC, datetime
from uuid import UUID

from PIL import Image

from kerf.core.document import (
    CutSettings,
    Document,
    EllipseShape,
    ImageShape,
    Layer,
    PathShape,
    PolygonShape,
    RectShape,
    TextShape,
)

T0 = datetime(2024, 1, 1, tzinfo=UTC)


def uid(n: int) -> UUID:
    return UUID(int=n)


def png_bytes(size: tuple[int, int] = (4, 3), mode: str = "L", color: object = 128) -> bytes:
    buf = io.BytesIO()
    Image.new(mode, size, color).save(buf, "PNG")  # type: ignore[arg-type]
    return buf.getvalue()


def png_header_only(w: int, h: int) -> bytes:
    """A PNG that declares w x h pixels but carries no image data."""

    def chunk(tag: bytes, body: bytes) -> bytes:
        crc = zlib.crc32(tag + body) & 0xFFFFFFFF
        return struct.pack(">I", len(body)) + tag + body + struct.pack(">I", crc)

    ihdr = struct.pack(">IIBBBBB", w, h, 8, 0, 0, 0, 0)
    return b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", ihdr) + chunk(b"IEND", b"")


def make_doc(sha: str | None = None) -> Document:
    shapes: list[RectShape | EllipseShape | PolygonShape | PathShape | TextShape | ImageShape] = [
        RectShape(id=uid(1), layer_id="L1", w=10, h=5, corner_radius=1),
        EllipseShape(id=uid(2), layer_id="L1", rx=3, ry=2, transform=(1, 0, 0, 1, 5, 5)),
        PolygonShape(id=uid(3), layer_id="L1", sides=5, radius=4, star_inner_ratio=0.5),
        PathShape(id=uid(4), layer_id="L1", d="M0 0 L10 0 L10 10 Z"),
        TextShape(
            id=uid(5),
            layer_id="L1",
            text="hi",
            font_family="Sans",
            font_style="Regular",
            size_mm=5,
            align="center",
            outline_d="M0 0 L1 0 L1 1 Z",
        ),
    ]
    if sha is not None:
        shapes.append(ImageShape(id=uid(6), layer_id="L1", asset=sha, w_mm=4, h_mm=3))
    return Document(
        id=uid(100),
        name="demo",
        shapes=shapes,
        layers=[
            Layer(
                id="L1",
                name="one",
                color="#00ff00",
                mode="line",
                settings=CutSettings(speed_mm_min=1000, power_max_pct=50),
            )
        ],
        created_at=T0,
        modified_at=T0,
    )
