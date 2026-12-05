"""Wire protocol of the job server (A28): one JSON object per line, UTF-8, at most 16 MiB.

Request ``{"id", "method", "params"}``; reply ``{"id", "ok": true, "result"}`` or
``{"id", "ok": false, "error": {"code", "message"}}``. Error codes reuse the CLI exit meanings.
"""

from __future__ import annotations

import json
import socket
from dataclasses import dataclass
from typing import Any, Final, Literal

from kerf.app.services import MachineFault, PreflightBlocked, UsageError
from kerf.core.errors import (
    BusyError,
    ConnectError,
    GrblCommandError,
    KerfError,
    SafetyAckRequired,
    StreamerDesync,
)
from kerf.grbl.transport import TransportClosed

MAX_LINE: Final = 16 * 1024 * 1024
DEFAULT_TCP_PORT: Final = 47823
MAX_ID_LEN: Final = 128
RECV_CHUNK: Final = 64 * 1024

ErrorCode = Literal["usage", "runtime", "safety", "machine"]
ERROR_CODES: Final[tuple[str, ...]] = ("usage", "runtime", "safety", "machine")
EXIT_FOR_CODE: Final = {"usage": 2, "runtime": 1, "safety": 3, "machine": 4}

RequestId = str | int | None


class ProtocolError(KerfError):
    """A request could not be decoded or names an unknown method; ``code`` goes on the wire."""

    def __init__(self, code: ErrorCode, message: str) -> None:
        self.code: ErrorCode = code
        super().__init__(message)


class SafetyRefused(SafetyAckRequired):
    """A request that would lead to firing was refused (TCP confirm, wrong uid, missing answer)."""


class LineTooLong(ProtocolError):  # noqa: N818 - reads naturally on the wire
    def __init__(self, limit: int) -> None:
        super().__init__("usage", f"request line longer than {limit} bytes")


@dataclass(frozen=True, slots=True)
class Request:
    id: RequestId
    method: str
    params: dict[str, Any]


def _valid_id(value: object) -> bool:
    if value is None:
        return True
    if isinstance(value, bool):
        return False
    if isinstance(value, int):
        return -(2**53) <= value <= 2**53
    return isinstance(value, str) and len(value) <= MAX_ID_LEN


def _reject_constant(name: str) -> Any:
    raise ValueError(f"{name} is not valid JSON")


def decode_request(line: bytes) -> Request:
    """Parse one request line; raises ``ProtocolError('usage', ...)`` on anything malformed."""
    try:
        text = line.decode("utf-8")
        raw = json.loads(text, parse_constant=_reject_constant)
    except (UnicodeDecodeError, ValueError, RecursionError) as exc:
        raise ProtocolError("usage", f"invalid JSON: {type(exc).__name__}") from exc
    if not isinstance(raw, dict):
        raise ProtocolError("usage", "a request must be a JSON object")
    extra = set(raw) - {"id", "method", "params"}
    if extra:
        raise ProtocolError("usage", f"unknown request field(s): {', '.join(sorted(extra))}")
    rid = raw.get("id")
    if not _valid_id(rid):
        raise ProtocolError("usage", "id must be a string, an integer or null")
    method = raw.get("method")
    if not isinstance(method, str) or not method:
        raise ProtocolError("usage", "method must be a non-empty string")
    params = raw.get("params", {})
    if params is None:
        params = {}
    if not isinstance(params, dict):
        raise ProtocolError("usage", "params must be a JSON object")
    return Request(rid, method, params)


def request_id_of(line: bytes) -> RequestId:
    """Best-effort id of a request that failed to decode, so the error reply can carry it."""
    try:
        raw = json.loads(line.decode("utf-8"), parse_constant=_reject_constant)
    except (UnicodeDecodeError, ValueError, RecursionError):
        return None
    rid = raw.get("id") if isinstance(raw, dict) else None
    return rid if _valid_id(rid) else None


def encode(obj: dict[str, Any]) -> bytes:
    return json.dumps(obj, separators=(",", ":"), ensure_ascii=True).encode("ascii") + b"\n"


def ok_reply(rid: RequestId, result: Any) -> bytes:
    return encode({"id": rid, "ok": True, "result": result})


def error_reply(rid: RequestId, code: ErrorCode, message: str) -> bytes:
    msg = " ".join(message.split())[:500] or "failed"
    return encode({"id": rid, "ok": False, "error": {"code": code, "message": msg}})


def code_for(exc: BaseException) -> ErrorCode:
    """Map an exception to a wire error code, mirroring the CLI exit codes (A27)."""
    if isinstance(exc, ProtocolError):
        return exc.code
    if isinstance(exc, UsageError):
        return "usage"
    if isinstance(exc, SafetyAckRequired | PreflightBlocked):
        return "safety"
    if isinstance(
        exc,
        MachineFault | ConnectError | GrblCommandError | BusyError | TransportClosed
        | StreamerDesync,
    ):  # fmt: skip
        return "machine"
    return "runtime"


def exception_for(code: object, message: str) -> KerfError:
    """Client side: turn an error reply into the exception the CLI maps to the same exit code."""
    if code == "usage":
        return UsageError(message)
    if code == "safety":
        return SafetyRefused(message)
    if code == "machine":
        return MachineFault(message)
    return KerfError(message)


class LineReader:
    """Reads newline-terminated lines from a socket without ever buffering more than ``limit``."""

    def __init__(self, sock: socket.socket, limit: int = MAX_LINE) -> None:
        self._sock = sock
        self._limit = limit
        self._buf = bytearray()
        self._scanned = 0

    def readline(self) -> bytes | None:
        """The next line without its newline; ``None`` at end of stream.

        Raises ``LineTooLong`` once more than ``limit`` bytes arrive without a newline, and
        lets ``TimeoutError``/``OSError`` from the socket through.
        """
        while True:
            nl = self._buf.find(b"\n", self._scanned)
            if nl >= 0:
                if nl > self._limit:
                    raise LineTooLong(self._limit)
                line = bytes(self._buf[:nl])
                del self._buf[: nl + 1]
                self._scanned = 0
                return line.rstrip(b"\r")
            self._scanned = len(self._buf)
            if len(self._buf) > self._limit:
                raise LineTooLong(self._limit)
            chunk = self._sock.recv(RECV_CHUNK)
            if not chunk:
                return None
            self._buf += chunk
