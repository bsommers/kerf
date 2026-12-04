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


class ProjectLoadError(KerfError):
    """A project file is unreadable, hostile or invalid. `.where` is a JSON path or zip member."""

    def __init__(self, message: str, where: str | None = None) -> None:
        self.where = where
        self.reason = message
        super().__init__(f"{where}: {message}" if where else message)


class SchemaVersionError(ProjectLoadError):
    """The file's schema_version is newer than this build understands."""


class ProjectSaveError(KerfError):
    """A project (or other file) could not be written; the previous file is untouched."""


class AssetError(KerfError, ValueError):
    """An asset (image) was rejected: wrong type, too large or undecodable."""


class StreamerDesync(KerfError):  # noqa: N818 - name fixed by the plan
    """An acknowledgement arrived with no line pending, or the stream is otherwise misaligned."""


class CapabilityError(KerfError):
    """The machine or its profile does not support the requested operation."""


class BusyError(KerfError):
    """The controller is not in a state that accepts this operation (running, not connected)."""


class SafetyAckRequired(KerfError):  # noqa: N818 - name fixed by the plan
    """A laser-firing operation was requested before the session safety acknowledgement."""


class ConsoleBlockedError(KerfError):
    """A console line was refused by the console filter. `.reason` says why."""

    def __init__(self, reason: str) -> None:
        self.reason = reason
        super().__init__(f"console line blocked: {reason}")


class ConnectError(KerfError):
    """The controller could not complete the connection handshake."""


class GrblCommandError(KerfError):
    """GRBL answered ``error:N`` to a command. `.code` is N."""

    def __init__(self, code: int, text: str) -> None:
        self.code = code
        self.text = text
        super().__init__(f"error:{code} {text}")


class GcodeParseError(KerfError, ValueError):
    """G-code outside the supported subset. `.line_no` is 1-based."""

    def __init__(self, line_no: int, message: str) -> None:
        self.line_no = line_no
        self.reason = message
        super().__init__(f"line {line_no}: {message}")


class ImportFileError(KerfError, ValueError):
    """An SVG, DXF or image file could not be imported (unsupported, hostile or too large)."""

    def __init__(self, message: str, path_name: str | None = None) -> None:
        self.path_name = path_name
        self.reason = message
        super().__init__(f"{path_name}: {message}" if path_name else message)


class BatchError(KerfError):
    """A batch file or its saved state is invalid, or resuming it is not allowed."""
