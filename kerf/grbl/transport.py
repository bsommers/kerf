"""Byte transports for GRBL: ``Transport``, ``SerialTransport`` and ``open_transport``."""

from __future__ import annotations

import contextlib
import threading
from collections.abc import Callable
from typing import Any, Protocol, runtime_checkable
from urllib.parse import parse_qs, urlsplit

import serial  # type: ignore[import-untyped]

from kerf.core.errors import KerfError

WRITE_TIMEOUT_S = 1.0
FAKE_SCHEME = "fake://"


class TransportClosed(KerfError):  # noqa: N818 - name fixed by the plan
    """The transport is closed or the device disconnected."""


class TransportWriteTimeout(TransportClosed):
    """A write did not complete within the write timeout; the port has been closed."""


class InvalidTransportUrlError(KerfError, ValueError):
    """A ``fake://`` URL has an unknown or malformed option."""


@runtime_checkable
class Transport(Protocol):
    def open(self) -> None: ...

    def close(self) -> None: ...

    def write(self, data: bytes) -> None: ...

    def write_realtime(self, byte: bytes) -> None:
        """Send one realtime byte without ever waiting on the line-write lock."""
        ...

    def readline(self, timeout_s: float) -> str | None:
        """Return one line without its terminator, or None on timeout. Raises TransportClosed."""
        ...

    @property
    def is_open(self) -> bool: ...


class SerialTransport:
    """pyserial-backed transport. Realtime bytes use ``write_realtime`` and a separate lock."""

    def __init__(
        self,
        port: str,
        baud: int,
        *,
        serial_factory: Callable[..., Any] | None = None,
    ) -> None:
        self.port = port
        self.baud = baud
        self._factory: Callable[..., Any] = serial_factory or serial.Serial
        self._ser: Any = None
        self._line_lock = threading.Lock()
        self._rt_lock = threading.Lock()

    def open(self) -> None:
        try:
            self._ser = self._factory(
                port=self.port,
                baudrate=self.baud,
                timeout=0.0,
                write_timeout=WRITE_TIMEOUT_S,
            )
        except (serial.SerialException, OSError) as exc:
            self._ser = None
            raise TransportClosed(f"cannot open {self.port}: {exc}") from exc

    def close(self) -> None:
        ser, self._ser = self._ser, None
        if ser is not None:
            with contextlib.suppress(serial.SerialException, OSError):
                ser.close()

    @property
    def is_open(self) -> bool:
        ser = self._ser
        return ser is not None and bool(ser.is_open)

    def _require(self) -> Any:
        ser = self._ser
        if ser is None or not ser.is_open:
            raise TransportClosed("transport is closed")
        return ser

    def _send(self, data: bytes) -> None:
        ser = self._require()
        try:
            ser.write(data)
            ser.flush()
        except serial.SerialTimeoutException as exc:
            self.close()
            raise TransportWriteTimeout("serial write timed out") from exc
        except (serial.SerialException, OSError) as exc:
            self.close()
            raise TransportClosed(f"serial write failed: {exc}") from exc

    def write(self, data: bytes) -> None:
        with self._line_lock:
            self._send(data)

    def write_realtime(self, byte: bytes) -> None:
        """Send a realtime byte without ever waiting on the line-write lock."""
        with self._rt_lock:
            self._send(byte)

    def readline(self, timeout_s: float) -> str | None:
        ser = self._require()
        try:
            ser.timeout = timeout_s
            raw: bytes = ser.readline()
        except (serial.SerialException, OSError) as exc:
            self.close()
            raise TransportClosed(f"serial read failed: {exc}") from exc
        if not raw.endswith(b"\n"):
            return None
        return raw.decode("ascii", errors="replace").rstrip("\r\n")


def _parse_fake(url: str) -> Transport:
    from kerf.grbl.fake import FakeGrbl  # local import: fake imports this module

    query = parse_qs(urlsplit(url).query, keep_blank_values=True)
    known = {"homing", "rx", "time_scale"}
    unknown = set(query) - known
    if unknown:
        raise InvalidTransportUrlError(f"unknown fake option(s): {', '.join(sorted(unknown))}")

    def one(key: str, default: str) -> str:
        return query[key][-1] if key in query else default

    try:
        rx = int(one("rx", "128"))
        time_scale = float(one("time_scale", "0"))
    except ValueError as exc:
        raise InvalidTransportUrlError(f"bad fake option value: {exc}") from exc
    homing = one("homing", "1")
    if homing not in ("0", "1"):
        raise InvalidTransportUrlError("homing must be 0 or 1")
    if rx < 2 or time_scale < 0:
        raise InvalidTransportUrlError("rx must be >= 2 and time_scale >= 0")
    return FakeGrbl({22: homing}, rx_buffer=rx, time_scale=time_scale)


def open_transport(url_or_port: str, baud: int) -> Transport:
    """Build (but do not open) a transport from a ``fake://`` URL or a serial port name."""
    if url_or_port.startswith(FAKE_SCHEME):
        return _parse_fake(url_or_port)
    return SerialTransport(url_or_port, baud)
