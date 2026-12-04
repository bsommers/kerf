"""2-D geometry primitives: points, rects, affine transforms and SVG path flattening.

All lengths are millimetres. This module is pure Python and sits on the hot path
of later planners, hence frozen slotted dataclasses and a linear-time tokenizer.
"""

from __future__ import annotations

import math
import re
from collections.abc import Iterable
from dataclasses import dataclass
from typing import Final

from kerf.core.errors import PathSyntaxError, SingularTransformError

Affine = tuple[float, float, float, float, float, float]
IDENTITY: Final[Affine] = (1.0, 0.0, 0.0, 1.0, 0.0, 0.0)

MAX_POINTS: Final[int] = 2_000_000
_SINGULAR_EPS: Final[float] = 1e-12


@dataclass(frozen=True, slots=True)
class Pt:
    x: float
    y: float


@dataclass(frozen=True, slots=True)
class Rect:
    x0: float
    y0: float
    x1: float
    y1: float

    def __post_init__(self) -> None:
        if not (self.x0 <= self.x1 and self.y0 <= self.y1):
            raise ValueError(f"invalid Rect: ({self.x0}, {self.y0}, {self.x1}, {self.y1})")

    @property
    def width(self) -> float:
        return self.x1 - self.x0

    @property
    def height(self) -> float:
        return self.y1 - self.y0


@dataclass(frozen=True, slots=True)
class Polyline:
    pts: tuple[Pt, ...]
    closed: bool


# ---------------------------------------------------------------- affine


def compose(a: Affine, b: Affine) -> Affine:
    """Return the transform that applies ``b`` first, then ``a``."""
    a1, b1, c1, d1, e1, f1 = a
    a2, b2, c2, d2, e2, f2 = b
    return (
        a1 * a2 + c1 * b2,
        b1 * a2 + d1 * b2,
        a1 * c2 + c1 * d2,
        b1 * c2 + d1 * d2,
        a1 * e2 + c1 * f2 + e1,
        b1 * e2 + d1 * f2 + f1,
    )


def invert(a: Affine) -> Affine:
    m, b, c, d, e, f = a
    det = m * d - b * c
    if not abs(det) >= _SINGULAR_EPS:  # also catches NaN
        raise SingularTransformError(f"transform is singular (det={det:g})")
    return (
        d / det,
        -b / det,
        -c / det,
        m / det,
        (c * f - d * e) / det,
        (b * e - m * f) / det,
    )


def apply(a: Affine, p: Pt) -> Pt:
    return Pt(a[0] * p.x + a[2] * p.y + a[4], a[1] * p.x + a[3] * p.y + a[5])


def translate(dx: float, dy: float) -> Affine:
    return (1.0, 0.0, 0.0, 1.0, dx, dy)


def scale(sx: float, sy: float | None = None) -> Affine:
    return (sx, 0.0, 0.0, sx if sy is None else sy, 0.0, 0.0)


def rotate_deg(deg: float) -> Affine:
    """Counter-clockwise rotation (Y-up). Multiples of 90 degrees are exact."""
    q = deg / 90.0
    if q == math.floor(q):
        c, s = ((1.0, 0.0), (0.0, 1.0), (-1.0, 0.0), (0.0, -1.0))[int(q) % 4]
    else:
        r = math.radians(deg)
        c, s = math.cos(r), math.sin(r)
    return (c, s, -s, c, 0.0, 0.0)


def bounds(polys: Iterable[Polyline]) -> Rect | None:
    x0 = y0 = math.inf
    x1 = y1 = -math.inf
    seen = False
    for poly in polys:
        for p in poly.pts:
            seen = True
            if p.x < x0:
                x0 = p.x
            if p.x > x1:
                x1 = p.x
            if p.y < y0:
                y0 = p.y
            if p.y > y1:
                y1 = p.y
    return Rect(x0, y0, x1, y1) if seen else None


# ---------------------------------------------------------------- path parsing

_TOKEN: Final = re.compile(
    r"(?P<c>[MmZzLlHhVvCcSsQqTtAa])"
    r"|(?P<n>[+-]?(?:\d+\.?\d*|\.\d+)(?:[eE][+-]?\d+)?)"
    r"|[\s,]+"
    r"|(?P<x>.)",
    re.DOTALL,
)
_NUMBER: Final = re.compile(r"[+-]?(?:\d+\.?\d*|\.\d+)(?:[eE][+-]?\d+)?")
_ARITY: Final[dict[str, int]] = {
    "m": 2,
    "l": 2,
    "h": 1,
    "v": 1,
    "c": 6,
    "s": 4,
    "q": 4,
    "t": 2,
    "a": 7,
    "z": 0,
}


def _flatten(d: str, tol: float) -> list[Polyline]:
    # Tokenize (stops at the first illegal character, so garbage fails fast).
    toks: list[tuple[str, int]] = []
    add = toks.append
    for m in _TOKEN.finditer(d):
        g = m.lastgroup
        if g == "c" or g == "n":
            add((m.group(), m.start()))
        elif g == "x":
            raise PathSyntaxError(f"unexpected character {m.group()!r}", m.start())
    end = len(d)
    nt = len(toks)
    if nt == 0:
        return []

    out: list[Polyline] = []
    pts: list[Pt] = []
    count = 0
    i = 0
    cx = cy = 0.0  # current point
    sx = sy = 0.0  # subpath start
    lastx = lasty = 0.0  # last point appended to pts (for duplicate dropping)
    ctrl_x = ctrl_y = 0.0  # previous curve control point
    prev = ""  # previous command (lowercase)

    def flush(closed: bool) -> None:
        if closed and len(pts) > 1 and pts[-1] == pts[0]:
            pts.pop()
        if len(pts) >= 2:
            out.append(Polyline(tuple(pts), closed))

    def charge(n: int, pos: int) -> None:
        nonlocal count
        count += n
        if count > MAX_POINTS:
            raise PathSyntaxError("too many points", pos)

    first = toks[0][0]
    if first not in "Mm":
        raise PathSyntaxError("path must start with a moveto (M or m)", toks[0][1])

    while i < nt:
        cmd, cpos = toks[i]
        if not cmd[0].isalpha():
            raise PathSyntaxError("expected a command letter", cpos)
        i += 1
        lc = cmd.lower()
        rel = cmd == lc
        arity = _ARITY[lc]
        if lc == "z":
            flush(True)
            pts = [Pt(sx, sy)]
            cx, cy = sx, sy
            lastx, lasty = sx, sy
            prev = "z"
            continue
        nargs = 0
        while True:
            # gather one argument set
            args: list[float] = []
            for k in range(arity):
                if i >= nt:
                    raise PathSyntaxError("missing coordinates", end if k == 0 else toks[-1][1])
                text, pos = toks[i]
                if lc == "a" and (k == 3 or k == 4):
                    if text[0] not in "01" or text[0].isalpha():
                        raise PathSyntaxError("bad arc flag", pos)
                    if len(text) == 1:
                        i += 1
                    else:
                        rest = text[1:]
                        if not _NUMBER.fullmatch(rest):
                            raise PathSyntaxError("bad arc flag", pos)
                        toks[i] = (rest, pos + 1)
                    args.append(float(text[0]))
                    continue
                if text[0].isalpha():
                    raise PathSyntaxError("missing coordinates", pos)
                v = float(text)
                if not math.isfinite(v):
                    raise PathSyntaxError("non-finite number", pos)
                args.append(v)
                i += 1

            # execute
            if lc == "m" and nargs == 0:
                flush(False)
                x, y = args
                if rel:
                    x += cx
                    y += cy
                cx, cy = sx, sy = x, y
                pts = [Pt(x, y)]
                lastx, lasty = x, y
                charge(1, cpos)
                prev = "m"
            elif lc in ("m", "l", "h", "v"):
                if lc == "h":
                    x, y = (args[0] + cx if rel else args[0]), cy
                elif lc == "v":
                    x, y = cx, (args[0] + cy if rel else args[0])
                else:
                    x, y = args
                    if rel:
                        x += cx
                        y += cy
                if x != lastx or y != lasty:
                    pts.append(Pt(x, y))
                    lastx, lasty = x, y
                    charge(1, cpos)
                cx, cy = x, y
                prev = "l"
            elif lc in ("c", "s", "q", "t"):
                if lc == "c":
                    x1, y1, x2, y2, x, y = args
                    if rel:
                        x1 += cx
                        y1 += cy
                        x2 += cx
                        y2 += cy
                        x += cx
                        y += cy
                    cubic = True
                elif lc == "s":
                    x2, y2, x, y = args
                    if rel:
                        x2 += cx
                        y2 += cy
                        x += cx
                        y += cy
                    if prev in ("c", "s"):
                        x1, y1 = 2 * cx - ctrl_x, 2 * cy - ctrl_y
                    else:
                        x1, y1 = cx, cy
                    cubic = True
                elif lc == "q":
                    x1, y1, x, y = args
                    if rel:
                        x1 += cx
                        y1 += cy
                        x += cx
                        y += cy
                    cubic = False
                    x2 = y2 = 0.0
                else:  # t
                    x, y = args
                    if rel:
                        x += cx
                        y += cy
                    if prev in ("q", "t"):
                        x1, y1 = 2 * cx - ctrl_x, 2 * cy - ctrl_y
                    else:
                        x1, y1 = cx, cy
                    cubic = False
                    x2 = y2 = 0.0
                if cubic:
                    mx = max(
                        abs(cx - 2 * x1 + x2),
                        abs(x1 - 2 * x2 + x),
                        abs(cy - 2 * y1 + y2),
                        abs(y1 - 2 * y2 + y),
                    )
                    dd = 6.0 * mx * math.sqrt(2.0)
                else:
                    mx = max(abs(cx - 2 * x1 + x), abs(cy - 2 * y1 + y))
                    dd = 2.0 * mx * math.sqrt(2.0)
                # error <= dd / (8 n^2); slight safety margin
                nseg = max(1, math.ceil(math.sqrt(dd / (8.0 * tol)) * 1.0000001))
                charge(nseg, cpos)
                for s in range(1, nseg + 1):
                    if s == nseg:
                        px, py = x, y
                    else:
                        t = s / nseg
                        u = 1.0 - t
                        if cubic:
                            a0, a1, a2, a3 = u * u * u, 3 * u * u * t, 3 * u * t * t, t * t * t
                            px = a0 * cx + a1 * x1 + a2 * x2 + a3 * x
                            py = a0 * cy + a1 * y1 + a2 * y2 + a3 * y
                        else:
                            a0, a1, a2 = u * u, 2 * u * t, t * t
                            px = a0 * cx + a1 * x1 + a2 * x
                            py = a0 * cy + a1 * y1 + a2 * y
                    if px != lastx or py != lasty:
                        pts.append(Pt(px, py))
                        lastx, lasty = px, py
                if cubic:
                    ctrl_x, ctrl_y = x2, y2
                else:
                    ctrl_x, ctrl_y = x1, y1
                cx, cy = x, y
                prev = lc
            else:  # arc
                rx, ry, rot, fa, fs, x, y = args
                if rel:
                    x += cx
                    y += cy
                _arc(pts, cx, cy, rx, ry, rot, fa != 0.0, fs != 0.0, x, y, tol, charge, cpos)
                if pts:
                    lastx, lasty = pts[-1].x, pts[-1].y
                cx, cy = x, y
                prev = "a"
            nargs += 1
            if i >= nt or toks[i][0][0].isalpha():
                break
            if lc == "m":
                lc = "l"
        # consumed one command with its repeats
    flush(False)
    # finiteness check (overflow in intermediate arithmetic)
    isfinite = math.isfinite
    for poly in out:
        for p in poly.pts:
            if not (isfinite(p.x) and isfinite(p.y)):
                raise PathSyntaxError("non-finite coordinate")
    return out


def _arc(
    pts: list[Pt],
    x1: float,
    y1: float,
    rx: float,
    ry: float,
    rot_deg: float,
    large: bool,
    sweep: bool,
    x2: float,
    y2: float,
    tol: float,
    charge: object,
    pos: int,
) -> None:
    if x1 == x2 and y1 == y2:
        return
    rx = abs(rx)
    ry = abs(ry)
    if rx == 0.0 or ry == 0.0:
        pts.append(Pt(x2, y2))
        return
    phi = math.radians(rot_deg)
    cp, sp = math.cos(phi), math.sin(phi)
    dx2, dy2 = (x1 - x2) / 2.0, (y1 - y2) / 2.0
    x1p = cp * dx2 + sp * dy2
    y1p = -sp * dx2 + cp * dy2
    lam = (x1p / rx) ** 2 + (y1p / ry) ** 2
    if lam > 1.0:
        sl = math.sqrt(lam)
        rx *= sl
        ry *= sl
    rx2, ry2 = rx * rx, ry * ry
    num = rx2 * ry2 - rx2 * y1p * y1p - ry2 * x1p * x1p
    den = rx2 * y1p * y1p + ry2 * x1p * x1p
    coef = 0.0 if den == 0.0 else math.sqrt(max(0.0, num / den))
    if large == sweep:
        coef = -coef
    cxp = coef * rx * y1p / ry
    cyp = -coef * ry * x1p / rx
    cx = cp * cxp - sp * cyp + (x1 + x2) / 2.0
    cy = sp * cxp + cp * cyp + (y1 + y2) / 2.0
    th1 = math.atan2((y1p - cyp) / ry, (x1p - cxp) / rx)
    th2 = math.atan2((-y1p - cyp) / ry, (-x1p - cxp) / rx)
    dth = th2 - th1
    if sweep and dth < 0:
        dth += 2.0 * math.pi
    elif not sweep and dth > 0:
        dth -= 2.0 * math.pi
    r = max(rx, ry)
    ratio = min(tol / r, 1.0)
    step = 2.0 * math.acos(1.0 - ratio)
    n = max(1, math.ceil(abs(dth) / step * 1.0000001)) if step > 0 else 1
    charge(n, pos)  # type: ignore[operator]
    last = pts[-1] if pts else None
    for s in range(1, n + 1):
        if s == n:
            px, py = x2, y2
        else:
            th = th1 + dth * s / n
            ex, ey = rx * math.cos(th), ry * math.sin(th)
            px = cp * ex - sp * ey + cx
            py = sp * ex + cp * ey + cy
        if last is None or px != last.x or py != last.y:
            last = Pt(px, py)
            pts.append(last)


def flatten_path(d: str, tol_mm: float = 0.01) -> list[Polyline]:
    """Flatten SVG path data into polylines with max deviation <= ``tol_mm``."""
    if not tol_mm > 0.0 or not math.isfinite(tol_mm):
        raise ValueError(f"tol_mm must be a positive finite number, got {tol_mm!r}")
    try:
        return _flatten(d, tol_mm)
    except PathSyntaxError:
        raise
    except (OverflowError, ZeroDivisionError, ValueError) as exc:
        raise PathSyntaxError(f"numeric overflow ({exc})") from exc
