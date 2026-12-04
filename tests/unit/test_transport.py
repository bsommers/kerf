"""SerialTransport (with a fake serial object), open_transport URL parsing, port ranking."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest
import serial  # type: ignore[import-untyped]

from kerf.core.errors import KerfError
from kerf.grbl.fake import FakeGrbl
from kerf.grbl.ports import PortInfo, list_ports
from kerf.grbl.transport import (
    SerialTransport,
    TransportClosed,
    TransportWriteTimeout,
    open_transport,
)


class FakeSerial:
    def __init__(self, **kw: Any) -> None:
        self.kw = kw
        self.is_open = True
        self.written: list[bytes] = []
        self.rx = b""
        self.timeout: float | None = None
        self.fail_write: Exception | None = None
        self.fail_read: Exception | None = None

    def write(self, data: bytes) -> int:
        if self.fail_write:
            raise self.fail_write
        self.written.append(data)
        return len(data)

    def flush(self) -> None:
        pass

    def readline(self) -> bytes:
        if self.fail_read:
            raise self.fail_read
        line, sep, rest = self.rx.partition(b"\n")
        if not sep:
            return b""
        self.rx = rest
        return line + sep

    def close(self) -> None:
        self.is_open = False


def make() -> tuple[SerialTransport, FakeSerial]:
    holder: list[FakeSerial] = []

    def factory(**kw: Any) -> FakeSerial:
        s = FakeSerial(**kw)
        holder.append(s)
        return s

    t = SerialTransport("COM3", 115200, serial_factory=factory)
    t.open()
    return t, holder[0]


def test_open_uses_write_timeout_one_second() -> None:
    t, s = make()
    assert t.is_open
    assert s.kw["port"] == "COM3"
    assert s.kw["baudrate"] == 115200
    assert s.kw["write_timeout"] == 1.0


def test_write_and_readline() -> None:
    t, s = make()
    t.write(b"G0 X1\n")
    assert s.written == [b"G0 X1\n"]
    s.rx = b"ok\r\n"
    assert t.readline(0.01) == "ok"
    assert s.timeout == 0.01
    assert t.readline(0.01) is None


def test_write_realtime_writes_single_byte() -> None:
    t, s = make()
    t.write_realtime(b"?")
    assert s.written == [b"?"]


def test_realtime_does_not_wait_on_line_lock() -> None:
    t, s = make()
    with t._line_lock:  # a line write in progress holds this
        t.write_realtime(b"!")
    assert s.written == [b"!"]


@pytest.mark.parametrize("realtime", [False, True])
def test_write_timeout_raises_and_closes(realtime: bool) -> None:
    t, s = make()
    s.fail_write = serial.SerialTimeoutException("write timeout")
    send = t.write_realtime if realtime else t.write
    with pytest.raises(TransportWriteTimeout) as ei:
        send(b"!")
    assert isinstance(ei.value, TransportClosed)
    assert isinstance(ei.value, KerfError)
    assert not t.is_open


def test_serial_error_on_read_is_closed() -> None:
    t, s = make()
    s.fail_read = serial.SerialException("device disconnected")
    with pytest.raises(TransportClosed):
        t.readline(0.01)
    assert not t.is_open


def test_use_when_closed_raises() -> None:
    t, _ = make()
    t.close()
    assert not t.is_open
    with pytest.raises(TransportClosed):
        t.write(b"x")
    with pytest.raises(TransportClosed):
        t.readline(0)


def test_open_failure_is_transport_closed() -> None:
    def boom(**kw: Any) -> Any:
        raise serial.SerialException("no such port")

    t = SerialTransport("ttyUSB9", 115200, serial_factory=boom)
    with pytest.raises(TransportClosed):
        t.open()


def test_open_transport_fake_url() -> None:
    t = open_transport("fake://?homing=0&rx=64&time_scale=0.5", 115200)
    assert isinstance(t, FakeGrbl)
    assert not t.is_open
    t.open()
    assert t.rx_buffer == 64
    assert t.time_scale == 0.5
    assert t.settings[22] == "0"


def test_open_transport_fake_defaults() -> None:
    t = open_transport("fake://", 115200)
    assert isinstance(t, FakeGrbl)
    assert t.rx_buffer == 128
    assert t.time_scale == 0.0
    assert t.settings[22] == "1"


@pytest.mark.parametrize("url", ["fake://?rx=abc", "fake://?bogus=1", "fake://?rx=0"])
def test_open_transport_bad_fake_url(url: str) -> None:
    with pytest.raises(KerfError):
        open_transport(url, 115200)


def test_open_transport_serial_port_name() -> None:
    t = open_transport("COM3", 57600)
    assert isinstance(t, SerialTransport)
    assert not t.is_open


def _src(*items: tuple[str, str, int | None, int | None]) -> Any:
    def source() -> list[Any]:
        return [
            SimpleNamespace(device=d, description=desc, vid=v, pid=p) for d, desc, v, p in items
        ]

    return source


def test_ports_ranked_ch340_cp210x_first_then_by_device() -> None:
    src = _src(
        ("ttyS1", "n/a", None, None),
        ("ttyACM0", "Arduino", 0x2341, 0x0043),
        ("ttyUSB1", "CP2102", 0x10C4, 0xEA60),
        ("COM9", "other", 0x0403, 0x6001),
        ("ttyUSB0", "USB-SERIAL CH340", 0x1A86, 0x7523),
    )
    ports = list_ports(src)
    assert [p.device for p in ports] == ["ttyUSB0", "ttyUSB1", "COM9", "ttyACM0", "ttyS1"]
    assert ports[0] == PortInfo("ttyUSB0", "USB-SERIAL CH340", 0x1A86, 0x7523)


def test_ports_empty_and_default_source() -> None:
    assert list_ports(_src()) == []
    assert isinstance(list_ports(), list)
