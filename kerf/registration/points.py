"""Parse and write the ``--register points.json`` file: ``{design, machine, mode}``.

The file is untrusted input: it is size-capped, strictly typed (JSON numbers only, no strings or
booleans), limited to ``MAX_POINTS`` pairs, and every failure is a ``RegistrationError``.
"""

from __future__ import annotations

import json
import math
from collections.abc import Sequence
from pathlib import Path
from typing import Any, Final, cast, get_args

from kerf.core.geometry import Pt
from kerf.registration.fit import FitMode, RegistrationError

MAX_FILE_BYTES: Final[int] = 256 * 1024
MAX_POINTS: Final[int] = 64
MODES: Final[tuple[str, ...]] = get_args(FitMode)


def _points(raw: object, key: str) -> list[Pt]:
    if not isinstance(raw, list):
        raise RegistrationError("bad_shape", f"{key!r} must be a list of [x, y] pairs")
    if len(raw) > MAX_POINTS:
        raise RegistrationError("too_many_points", f"{key!r} has more than {MAX_POINTS} points")
    out: list[Pt] = []
    for item in raw:
        if not (isinstance(item, list) and len(item) == 2):
            raise RegistrationError("bad_shape", f"every {key!r} entry must be [x, y]")
        x, y = item
        for v in (x, y):
            if isinstance(v, bool) or not isinstance(v, int | float):
                raise RegistrationError("bad_shape", f"{key!r} coordinates must be numbers")
            if not math.isfinite(v):
                raise RegistrationError("non_finite", f"{key!r} coordinate is not finite")
        out.append(Pt(float(x), float(y)))
    return out


def parse_points(text: str) -> tuple[list[Pt], list[Pt], FitMode | None]:
    """Parse the JSON text into (design, machine, mode)."""
    try:
        raw: Any = json.loads(text)
    except (ValueError, RecursionError) as exc:
        raise RegistrationError("bad_json", f"not valid JSON: {exc}") from exc
    if not isinstance(raw, dict):
        raise RegistrationError("bad_shape", "top level must be an object")
    unknown = set(raw) - {"design", "machine", "mode"}
    if unknown:
        raise RegistrationError("bad_shape", f"unknown keys: {sorted(unknown)[:5]}")
    if "design" not in raw or "machine" not in raw:
        raise RegistrationError("bad_shape", "both 'design' and 'machine' are required")
    mode = raw.get("mode")
    if mode is not None and (not isinstance(mode, str) or mode not in MODES):
        raise RegistrationError("bad_mode", "mode must be translate, rigid or similarity")
    design = _points(raw["design"], "design")
    machine = _points(raw["machine"], "machine")
    fit_mode: FitMode | None = cast("FitMode | None", mode)
    return design, machine, fit_mode


def read_points(path: Path) -> tuple[list[Pt], list[Pt], FitMode | None]:
    try:
        with Path(path).open("rb") as fh:
            data = fh.read(MAX_FILE_BYTES + 1)
    except OSError as exc:
        raise RegistrationError("unreadable", f"cannot read {Path(path).name}: {exc}") from exc
    if len(data) > MAX_FILE_BYTES:
        raise RegistrationError("too_large", f"{Path(path).name} is larger than the size limit")
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise RegistrationError("bad_json", "file is not UTF-8 text") from exc
    return parse_points(text)


def dump_points(design: Sequence[Pt], machine: Sequence[Pt], mode: FitMode | None = None) -> str:
    """The JSON text ``read_points`` accepts, for saving captured points."""
    body: dict[str, Any] = {
        "design": [[p.x, p.y] for p in design],
        "machine": [[p.x, p.y] for p in machine],
    }
    if mode is not None:
        body["mode"] = mode
    return json.dumps(body, indent=2, allow_nan=False) + "\n"
