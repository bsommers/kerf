"""SVG import: svgelements on a defusedxml-sanitised tree. Output is PathShapes in mm."""

from __future__ import annotations

import hashlib
import io
import uuid
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Final

from svgelements import SVG, Matrix  # type: ignore[import-untyped]
from svgelements import Path as SvgPath
from svgelements import Shape as SvgShape

from kerf.core.document import Document, PathShape, Shape
from kerf.core.errors import ImportFileError
from kerf.core.units import MM_PER_IN
from kerf.importers import ImportResult
from kerf.importers.layers import LayerPicker
from kerf.importers.safe_xml import MAX_FILE_BYTES, check_limits, parse_svg_xml

MAX_SEGMENTS: Final = 1_000_000
_PX_TO_MM: Final = MM_PER_IN / 96.0
_NS: Final = uuid.UUID("6f1c7a52-3c1e-4c55-9d52-5d2a1a1a7e01")
_HREF: Final = ("href", "{http://www.w3.org/1999/xlink}href")


def _local(tag: object) -> str:
    return tag.rsplit("}", 1)[-1] if isinstance(tag, str) else ""


def _sanitise(root: ET.Element, warnings: list[str]) -> None:
    """Drop raster images and every non-fragment reference, so nothing external is followed."""
    external = 0
    images = 0
    for parent in list(root.iter()):
        for child in list(parent):
            if _local(child.tag) == "image":
                parent.remove(child)
                images += 1
        for attr in _HREF:
            v = parent.get(attr)
            if v is not None and not v.startswith("#"):
                del parent.attrib[attr]
                external += 1
    if images:
        warnings.append(f"ignored {images} raster <image> element(s)")
    if external:
        warnings.append(f"ignored {external} external reference(s)")


def _color(el: object, attr: str) -> str | None:
    c = getattr(el, attr, None)
    if c is None or getattr(c, "value", None) is None:
        return None
    h = c.hex
    return str(h)[:7].lower() if h else None


def import_svg(path: Path, doc: Document) -> ImportResult:
    name = path.name
    try:
        data = path.read_bytes() if path.stat().st_size <= MAX_FILE_BYTES else b""
    except OSError as exc:
        raise ImportFileError(f"cannot read file: {exc.strerror}", name) from exc
    if not data:
        raise ImportFileError("file is empty or larger than the 8 MiB limit", name)
    root = parse_svg_xml(data, name)
    check_limits(root, name)
    warnings: list[str] = []
    _sanitise(root, warnings)
    clean = ET.tostring(root)
    try:
        svg = SVG.parse(io.BytesIO(clean), reify=True, ppi=96.0)
    except Exception as exc:  # svgelements raises assorted types on malformed input
        raise ImportFileError(f"cannot parse SVG: {exc}", name) from exc

    picker = LayerPicker(doc)
    shapes: list[Shape] = []
    digest = hashlib.sha256(clean).hexdigest()
    segments = 0
    invisible = 0
    scale = Matrix.scale(_PX_TO_MM)
    collected: list[tuple[SvgPath, str]] = []
    try:
        for el in svg.elements():
            if not isinstance(el, SvgShape):
                continue
            p = abs(SvgPath(el) * scale)
            segments += len(p)
            if segments > MAX_SEGMENTS:
                raise ImportFileError("too many path segments", name)
            color = _color(el, "stroke") or _color(el, "fill")
            if color is None:
                invisible += 1
                continue
            collected.append((p, color))
        # SVG is y-down, the document is y-up: y_mm = H_mm - y_svg_mm
        if root.get("height") is not None or root.get("viewBox") is not None:
            height_mm = float(svg.height) * _PX_TO_MM
        else:
            tops = [bb[3] for bb in (p.bbox() for p, _ in collected) if bb is not None]
            height_mm = max(tops) if tops else 0.0
        flip = Matrix(1, 0, 0, -1, 0, height_mm)
        for p, color in collected:
            d = str(abs(p * flip).d(relative=False))
            if not d.strip():
                continue
            shapes.append(
                PathShape(
                    id=uuid.uuid5(_NS, f"{digest}:{len(shapes)}"),
                    layer_id=picker.for_color(color),
                    d=d,
                )
            )
    except ImportFileError:
        raise
    except Exception as exc:
        raise ImportFileError(f"cannot convert SVG geometry: {exc}", name) from exc
    if invisible:
        warnings.append(f"skipped {invisible} shape(s) with neither stroke nor fill")
    if not shapes:
        warnings.append("no drawable shapes found")
    return ImportResult(shapes, picker.created, warnings)
