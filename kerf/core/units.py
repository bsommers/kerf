"""Length units. Internal representation is always millimetres."""

from __future__ import annotations

import math
import re
from enum import StrEnum
from typing import Final

from kerf.core.errors import UnitParseError


class Unit(StrEnum):
    MM = "mm"
    IN = "in"


MM_PER_IN: Final = 25.4

_MM_PER_UNIT: Final[dict[Unit, float]] = {Unit.MM: 1.0, Unit.IN: MM_PER_IN}
_DEFAULT_DECIMALS: Final[dict[Unit, int]] = {Unit.MM: 2, Unit.IN: 3}

# One full-match pattern: optional sign, then a mixed number, a fraction or a
# decimal (with optional exponent), then an optional unit suffix. No eval.
_LENGTH_RE: Final = re.compile(
    r"""
    (?P<sign>[+-]?)
    (?:
        (?P<whole>\d+)\s+(?P<mnum>\d+)/(?P<mden>\d+)
      | (?P<fnum>\d+)/(?P<fden>\d+)
      | (?P<dec>(?:\d+\.?\d*|\.\d+)(?:e[+-]?\d+)?)
    )
    \s*
    (?P<unit>inches|inch|mm|in|")?
    """,
    re.IGNORECASE | re.VERBOSE,
)

_SUFFIX_UNIT: Final[dict[str, Unit]] = {
    "mm": Unit.MM,
    "in": Unit.IN,
    "inch": Unit.IN,
    "inches": Unit.IN,
    '"': Unit.IN,
}


def to_mm(v: float, u: Unit) -> float:
    """Convert a value expressed in `u` to millimetres."""
    return v * _MM_PER_UNIT[u]


def from_mm(mm: float, u: Unit) -> float:
    """Convert a value in millimetres to `u`."""
    return mm / _MM_PER_UNIT[u]


def parse_length(text: str, default: Unit) -> float:
    """Parse a length such as "3/8 in", "1 1/2in", '2"' or "10" into millimetres.

    A missing unit suffix means `default`. Raises UnitParseError on any input
    that is not a finite length.
    """
    stripped = text.strip()
    if not stripped:
        raise UnitParseError(text, "empty input")
    match = _LENGTH_RE.fullmatch(stripped)
    if match is None:
        raise UnitParseError(text, 'not a length (expected a number with optional mm/in/inch/")')

    if match.group("dec") is not None:
        magnitude = float(match.group("dec"))
    elif match.group("whole") is not None:
        den = int(match.group("mden"))
        if den == 0:
            raise UnitParseError(text, "fraction denominator is zero")
        magnitude = int(match.group("whole")) + int(match.group("mnum")) / den
    else:
        den = int(match.group("fden"))
        if den == 0:
            raise UnitParseError(text, "fraction denominator is zero")
        magnitude = int(match.group("fnum")) / den

    if match.group("sign") == "-":
        magnitude = -magnitude

    suffix = match.group("unit")
    unit = default if suffix is None else _SUFFIX_UNIT[suffix.lower()]
    mm = to_mm(magnitude, unit)
    if not math.isfinite(mm):
        raise UnitParseError(text, "value is not finite")
    return mm


def format_length(mm: float, u: Unit, decimals: int | None = None) -> str:
    """Format millimetres as a length in `u`, e.g. "12.70 mm" or "0.500 in".

    Defaults to 2 decimals for mm and 3 for in. Negative zero is normalised
    to "0". Raises ValueError for non-finite input.
    """
    if not math.isfinite(mm):
        raise ValueError(f"cannot format non-finite length {mm!r}")
    places = _DEFAULT_DECIMALS[u] if decimals is None else decimals
    text = f"{from_mm(mm, u):.{places}f}"
    if float(text) == 0.0:
        text = f"{0.0:.{places}f}"
    return f"{text} {u.value}"
