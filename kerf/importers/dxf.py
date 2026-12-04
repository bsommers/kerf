"""DXF import via ezdxf: LINE, LWPOLYLINE (bulge), CIRCLE, ARC, SPLINE, ELLIPSE, INSERT."""

from __future__ import annotations

import hashlib
import math
import uuid
from collections import Counter
from collections.abc import Iterable, Iterator
from pathlib import Path
from typing import Any, Final

from ezdxf import colors
from ezdxf.filemanagement import readfile
from ezdxf.lldxf.const import DXFError

from kerf.core.document import Document, PathShape, Shape
from kerf.core.errors import ImportFileError
from kerf.core.units import Unit, to_mm
from kerf.importers import ImportResult
from kerf.importers.layers import LayerPicker

MAX_FILE_BYTES: Final = 64 * 1024 * 1024
MAX_ENTITIES: Final = 200_000  # after INSERT expansion
MAX_INSERT_DEPTH: Final = 8
MAX_POINTS: Final = 1_000_000
_NS: Final = uuid.UUID("6f1c7a52-3c1e-4c55-9d52-5d2a1a1a7e02")
_TOL_MM: Final = 0.01
# $INSUNITS code -> mm per drawing unit (0 = unitless, handled separately)
_UNIT_MM: Final[dict[int, float]] = {1: 25.4, 2: 304.8, 4: 1.0, 5: 10.0, 6: 1000.0}


class _Budget:
    def __init__(self, name: str) -> None:
        self.name = name
        self.entities = 0
        self.points = 0

    def entity(self) -> None:
        self.entities += 1
        if self.entities > MAX_ENTITIES:
            raise ImportFileError(f"more than {MAX_ENTITIES} entities", self.name)

    def point(self, n: int) -> None:
        self.points += n
        if self.points > MAX_POINTS:
            raise ImportFileError("too many points", self.name)


def _precheck_blocks(dxf: Any, budget: _Budget) -> None:
    """Reject nested-INSERT expansion bombs before any entity is generated."""
    memo: dict[str, int] = {}
    active: set[str] = set()

    def size(entities: Iterable[Any]) -> int:
        total = 0
        for e in entities:
            total += 1
            if e.dxftype() == "INSERT":
                total += block_size(e.dxf.name)
            if total > MAX_ENTITIES:
                raise ImportFileError(f"more than {MAX_ENTITIES} entities", budget.name)
        return total

    def block_size(bname: str) -> int:
        if bname in memo:
            return memo[bname]
        if bname in active:
            raise ImportFileError("recursive block reference", budget.name)
        if bname not in dxf.blocks:
            return 0
        active.add(bname)
        try:
            memo[bname] = size(dxf.blocks.get(bname))
        except RecursionError as exc:
            raise ImportFileError("blocks nested too deeply", budget.name) from exc
        active.discard(bname)
        return memo[bname]

    size(dxf.modelspace())


def _expand(entities: Iterable[Any], budget: _Budget, depth: int = 0) -> Iterator[Any]:
    for e in entities:
        budget.entity()
        if e.dxftype() == "INSERT":
            if depth >= MAX_INSERT_DEPTH:
                raise ImportFileError("block nesting too deep", budget.name)
            yield from _expand(e.virtual_entities(), budget, depth + 1)
        else:
            yield e


def _f(v: float) -> str:
    return f"{v:.6f}".rstrip("0").rstrip(".") or "0"


def _arc(p1: tuple[float, float], r: float, large: bool, ccw: bool) -> str:
    return f"A{_f(r)} {_f(r)} 0 {int(large)} {int(ccw)} {_f(p1[0])} {_f(p1[1])}"


def _poly(pts: list[tuple[float, float]], closed: bool) -> str:
    d = f"M{_f(pts[0][0])} {_f(pts[0][1])}" + "".join(f"L{_f(x)} {_f(y)}" for x, y in pts[1:])
    return d + ("Z" if closed else "")


def _flat(e: Any, k: float, budget: _Budget) -> str | None:
    pts = [(v.x * k, v.y * k) for v in e.flattening(_TOL_MM / k)]
    budget.point(len(pts))
    return _poly(pts, False) if len(pts) >= 2 else None


def _entity_d(e: Any, k: float, budget: _Budget) -> str | None:
    t = e.dxftype()
    if t == "LINE":
        s, f = e.dxf.start, e.dxf.end
        return _poly([(s.x * k, s.y * k), (f.x * k, f.y * k)], False)
    if t == "LWPOLYLINE":
        pts = [(x * k, y * k, b) for x, y, _sw, _ew, b in e.get_points("xyseb")]
        if len(pts) < 2:
            return None
        budget.point(len(pts))
        closed = bool(e.closed)
        d = f"M{_f(pts[0][0])} {_f(pts[0][1])}"
        n = len(pts) if closed else len(pts) - 1
        for i in range(n):
            a, b = pts[i], pts[(i + 1) % len(pts)]
            if abs(a[2]) > 1e-9:
                chord = math.hypot(b[0] - a[0], b[1] - a[1])
                r = chord * (1 + a[2] ** 2) / (4 * abs(a[2]))
                d += _arc((b[0], b[1]), r, abs(a[2]) > 1, a[2] > 0)
            else:
                d += f"L{_f(b[0])} {_f(b[1])}"
        return d + ("Z" if closed else "")
    if t in ("CIRCLE", "ARC"):
        ext = e.dxf.extrusion
        if abs(ext.x) > 1e-9 or abs(ext.y) > 1e-9 or ext.z < 0:
            return _flat(e, k, budget)
        c, r = e.dxf.center, e.dxf.radius * k
        if r <= 0:
            return None
        cx, cy = c.x * k, c.y * k
        if t == "CIRCLE":
            east, west = (cx + r, cy), (cx - r, cy)
            head = f"M{_f(east[0])} {_f(east[1])}"
            return head + _arc(west, r, False, True) + _arc(east, r, False, True) + "Z"
        a0 = math.radians(e.dxf.start_angle)
        sweep = (e.dxf.end_angle - e.dxf.start_angle) % 360.0
        if sweep < 1e-9:
            sweep = 360.0
        steps = max(1, math.ceil(sweep / 180.0))
        d = ""
        for i in range(steps + 1):
            ang = a0 + math.radians(sweep) * i / steps
            p = (cx + r * math.cos(ang), cy + r * math.sin(ang))
            d += f"M{_f(p[0])} {_f(p[1])}" if i == 0 else _arc(p, r, sweep / steps > 180.0, True)
        return d
    if t in ("SPLINE", "ELLIPSE"):
        return _flat(e, k, budget)
    if t == "POLYLINE" and e.is_2d_polyline:
        pts2 = [(v.x * k, v.y * k) for v in e.points()]
        budget.point(len(pts2))
        return _poly(pts2, bool(e.is_closed)) if len(pts2) >= 2 else None
    return None


def _color(e: Any, doc: Any) -> str:
    rgb: tuple[int, int, int] | None = e.rgb if e.dxf.hasattr("true_color") else None
    if rgb is None:
        aci = e.dxf.color
        if aci in (0, 256):  # BYBLOCK / BYLAYER
            name = e.dxf.layer
            lay = doc.layers.get(name) if name in doc.layers else None
            if lay is not None and lay.rgb is not None:
                rgb = lay.rgb
            else:
                aci = abs(lay.color) if lay is not None else 7
        if rgb is None:
            rgb = (0, 0, 0) if aci == 7 else colors.aci2rgb(aci)
    return "#{:02x}{:02x}{:02x}".format(*rgb)


def import_dxf(path: Path, doc: Document, default_unit: Unit) -> ImportResult:
    name = path.name
    try:
        if path.stat().st_size > MAX_FILE_BYTES:
            raise ImportFileError(f"file is larger than {MAX_FILE_BYTES // (1 << 20)} MiB", name)
        raw = path.read_bytes()
    except OSError as exc:
        raise ImportFileError(f"cannot read file: {exc.strerror}", name) from exc
    try:
        dxf = readfile(path)
    except (DXFError, OSError, UnicodeError, ValueError, IndexError, KeyError, TypeError) as exc:
        raise ImportFileError(f"cannot read DXF: {exc}", name) from exc
    warnings: list[str] = []
    code = int(dxf.header.get("$INSUNITS", 0))
    if code in _UNIT_MM:
        k = _UNIT_MM[code]
    else:
        k = to_mm(1.0, default_unit)
        warnings.append(
            f"DXF declares no units; assuming {default_unit.value}"
            if code == 0
            else f"DXF unit code {code} is not supported; assuming {default_unit.value}"
        )
    digest = hashlib.sha256(raw).hexdigest()
    picker = LayerPicker(doc)
    shapes: list[Shape] = []
    skipped: Counter[str] = Counter()
    budget = _Budget(name)
    try:
        _precheck_blocks(dxf, budget)
        for e in _expand(dxf.modelspace(), budget):
            d = _entity_d(e, k, budget)
            if d is None:
                skipped[e.dxftype()] += 1
                continue
            shapes.append(
                PathShape(
                    id=uuid.uuid5(_NS, f"{digest}:{len(shapes)}"),
                    layer_id=picker.for_color(_color(e, dxf)),
                    d=d,
                )
            )
    except ImportFileError:
        raise
    except Exception as exc:
        raise ImportFileError(f"cannot convert DXF entities: {exc}", name) from exc
    for t in sorted(skipped):
        warnings.append(
            f"skipped {skipped[t]} unsupported {t} entit{'y' if skipped[t] == 1 else 'ies'}"
        )
    return ImportResult(shapes, picker.created, warnings)
