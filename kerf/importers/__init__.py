"""File importers: SVG, DXF and raster images (plan Task 19)."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from kerf.core.assets import AssetStore
from kerf.core.document import Document, Layer, Shape
from kerf.core.errors import ImportFileError
from kerf.core.units import Unit


@dataclass(frozen=True)
class ImportResult:
    shapes: list[Shape]
    layers_created: list[Layer]
    warnings: list[str]


def import_file(
    path: Path, doc: Document, assets: AssetStore, *, default_unit: Unit = Unit.MM
) -> ImportResult:
    """Import ``path`` (by extension) without mutating ``doc``; the caller adds the result."""
    from kerf.importers import dxf, image, svg

    path = Path(path)
    ext = path.suffix.lower()
    if ext not in (".svg", ".dxf", ".png", ".jpg", ".jpeg", ".bmp"):
        raise ImportFileError(f"unsupported file type {ext or '(none)'!r}", path.name)
    if not path.is_file():
        raise ImportFileError("file not found", path.name)
    if ext == ".svg":
        return svg.import_svg(path, doc)
    if ext == ".dxf":
        return dxf.import_dxf(path, doc, default_unit)
    return image.import_image(path, doc, assets)
