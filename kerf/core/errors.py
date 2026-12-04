"""Kerf exception hierarchy. Every error raised by kerf code derives from KerfError."""

from __future__ import annotations


class KerfError(Exception):
    """Base class for all Kerf errors."""


class UnitParseError(KerfError, ValueError):
    """A length string could not be parsed. `.text` holds the offending input."""

    def __init__(self, text: str, reason: str) -> None:
        self.text = text
        self.reason = reason
        super().__init__(f"cannot parse length {text!r}: {reason}")


class PathSyntaxError(KerfError, ValueError):
    """SVG path data is malformed. `.position` is the character offset (or -1 if unknown)."""

    def __init__(self, message: str, position: int = -1) -> None:
        self.position = position
        where = f" at offset {position}" if position >= 0 else ""
        super().__init__(f"invalid path data{where}: {message}")


class SingularTransformError(KerfError, ValueError):
    """An affine transform cannot be inverted (determinant ~ 0)."""
