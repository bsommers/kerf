"""Raster import (PNG/JPEG/BMP): header checked before decode, stored via the AssetStore."""

from __future__ import annotations

import io
import uuid
import warnings as pywarnings
from pathlib import Path
from typing import Any, Final

from PIL import Image, ImageOps

from kerf.core.assets import MAX_PIXELS, AssetStore
from kerf.core.document import Document, ImageShape
from kerf.core.errors import AssetError, ImportFileError
from kerf.core.units import MM_PER_IN
from kerf.importers import ImportResult
from kerf.importers.layers import LayerPicker

MAX_FILE_BYTES: Final = 256 * 1024 * 1024
DEFAULT_DPI: Final = 96.0
_MIN_DPI: Final = 10.0
_NS: Final = uuid.UUID("6f1c7a52-3c1e-4c55-9d52-5d2a1a1a7e03")
_ORIENTATION: Final = 0x0112


def _dpi(info: dict[Any, Any]) -> tuple[float, float] | None:
    raw = info.get("dpi")
    if isinstance(raw, tuple) and len(raw) == 2:
        try:
            x, y = float(raw[0]), float(raw[1])
        except (TypeError, ValueError):
            return None
        if x >= _MIN_DPI and y >= _MIN_DPI and x < 1e6 and y < 1e6:
            return x, y
    return None


def import_image(path: Path, doc: Document, assets: AssetStore) -> ImportResult:
    name = path.name
    try:
        if path.stat().st_size > MAX_FILE_BYTES:
            raise ImportFileError("file is too large", name)
        raw = path.read_bytes()
    except OSError as exc:
        raise ImportFileError(f"cannot read file: {exc.strerror}", name) from exc
    warnings: list[str] = []
    try:
        with pywarnings.catch_warnings():
            pywarnings.simplefilter("ignore")
            with Image.open(io.BytesIO(raw)) as im:
                w, h = im.size  # header only; nothing decoded yet
                if w <= 0 or h <= 0 or w * h > MAX_PIXELS:
                    raise ImportFileError(f"image has {w * h} pixels (limit {MAX_PIXELS})", name)
                im.verify()  # checks chunk structure/CRCs without decoding pixels
            with Image.open(io.BytesIO(raw)) as im:
                fmt = im.format
                dpi = _dpi(im.info)
                orientation = im.getexif().get(_ORIENTATION, 1)
                stored = raw
                if fmt not in ("PNG", "JPEG") or orientation not in (0, 1):
                    gray = ImageOps.exif_transpose(im) if orientation not in (0, 1) else im
                    gray.load()
                    if "A" in gray.getbands() or "transparency" in gray.info:
                        rgba = gray.convert("RGBA")
                        bg = Image.new("RGBA", rgba.size, (255, 255, 255, 255))
                        gray = Image.alpha_composite(bg, rgba)
                    gray = gray.convert("L")
                    w, h = gray.size
                    buf = io.BytesIO()
                    gray.save(buf, "PNG")
                    stored = buf.getvalue()
                if orientation in (5, 6, 7, 8) and stored is raw:
                    w, h = h, w
    except ImportFileError:
        raise
    except Exception as exc:  # Pillow raises many types on corrupt input
        raise ImportFileError(f"cannot read image: {exc}", name) from exc
    if dpi is None:
        dpi = (DEFAULT_DPI, DEFAULT_DPI)
        warnings.append(f"no DPI metadata; assuming {DEFAULT_DPI:g} dpi")
    try:
        sha = assets.put(stored)
    except AssetError as exc:
        raise ImportFileError(str(exc), name) from exc
    picker = LayerPicker(doc)
    shape = ImageShape(
        id=uuid.uuid5(_NS, sha),
        layer_id=picker.for_image(),
        asset=sha,
        w_mm=w / dpi[0] * MM_PER_IN,
        h_mm=h / dpi[1] * MM_PER_IN,
    )
    return ImportResult([shape], picker.created, warnings)
