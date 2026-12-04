"""Serial port discovery with the common GRBL USB bridges ranked first."""

from __future__ import annotations

from collections.abc import Callable, Iterable
from dataclasses import dataclass
from typing import Any

from serial.tools import list_ports as _list_ports  # type: ignore[import-untyped]

PREFERRED_IDS: frozenset[tuple[int, int]] = frozenset({(0x1A86, 0x7523), (0x10C4, 0xEA60)})


@dataclass(frozen=True, slots=True)
class PortInfo:
    device: str
    description: str
    vid: int | None
    pid: int | None


def _rank(p: PortInfo) -> tuple[int, str]:
    preferred = p.vid is not None and p.pid is not None and (p.vid, p.pid) in PREFERRED_IDS
    return (0 if preferred else 1, p.device)


def list_ports(source: Callable[[], Iterable[Any]] | None = None) -> list[PortInfo]:
    """List serial ports; CH340 and CP210x first, the rest by device name."""
    raw = source() if source is not None else _list_ports.comports()
    ports = [
        PortInfo(
            str(p.device),
            str(p.description or ""),
            p.vid if isinstance(p.vid, int) else None,
            p.pid if isinstance(p.pid, int) else None,
        )
        for p in raw
    ]
    return sorted(ports, key=_rank)
