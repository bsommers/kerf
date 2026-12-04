"""GRBL line streamer: character-counting (or ping-pong) flow control. No threads, no I/O."""

from __future__ import annotations

import re
from collections import deque
from collections.abc import Iterable, Iterator
from dataclasses import dataclass
from typing import Any, Literal

from kerf.core.errors import StreamerDesync
from kerf.grbl.protocol import Error, Ok

_COMMENT = re.compile(r"\([^)]*\)|;.*")


def strip_gcode_line(raw: str) -> str:
    """Remove ``(...)`` and ``;`` comments and surrounding whitespace."""
    return _COMMENT.sub("", raw).strip()


def iter_stream_lines(lines: Iterable[str]) -> Iterator[tuple[int, str]]:
    """Yield ``(source_index, text)`` for lines that carry code (comments/blanks dropped)."""
    for i, raw in enumerate(lines):
        text = strip_gcode_line(raw)
        if text:
            yield i, text


@dataclass(slots=True)
class _Pending:
    line: str
    cost: int
    source: int | None
    tag: Any


class Streamer:
    """Tracks bytes in GRBL's RX buffer. A line costs ``len(line)+1``; usable = rx_buffer-1."""

    def __init__(self, rx_buffer: int, mode: Literal["char_count", "ping_pong"] = "char_count"):
        if rx_buffer < 2:
            raise ValueError("rx_buffer must be >= 2")
        if mode not in ("char_count", "ping_pong"):
            raise ValueError(f"unknown streaming mode {mode!r}")
        self.rx_buffer = rx_buffer
        self.mode = mode
        self.usable = rx_buffer - 1
        self._pending: deque[_Pending] = deque()
        self._bytes = 0
        self._sent_sources: list[int | None] = []
        self.last_source: int | None = None
        self.last_tag: Any = None

    @property
    def in_flight(self) -> int:
        """Bytes currently counted against the RX buffer."""
        return self._bytes

    @property
    def pending(self) -> int:
        """Number of sent lines still waiting for their ok/error."""
        return len(self._pending)

    @property
    def sent_count(self) -> int:
        return len(self._sent_sources)

    def source_line(self, sent_index: int) -> int | None:
        """Source (file) line index of the ``sent_index``-th streamed line."""
        return self._sent_sources[sent_index]

    def can_send(self, line: str) -> bool:
        cost = len(line) + 1
        if cost > self.usable:
            raise ValueError(
                f"line of {len(line)} chars exceeds the GRBL buffer ({self.usable} usable bytes)"
            )
        if self.mode == "ping_pong":
            return not self._pending
        return self._bytes + cost <= self.usable

    def on_sent(self, line: str, source_line: int | None = None, tag: Any = None) -> None:
        if not self.can_send(line):
            raise ValueError("on_sent called when the line does not fit in the buffer")
        cost = len(line) + 1
        self._pending.append(_Pending(line, cost, source_line, tag))
        self._bytes += cost
        self._sent_sources.append(source_line)

    def on_ack(self, msg: Ok | Error) -> str:
        if not self._pending:
            raise StreamerDesync(f"{msg!r} received with no line pending")
        p = self._pending.popleft()
        self._bytes -= p.cost
        self.last_source = p.source
        self.last_tag = p.tag
        return p.line

    def clear(self) -> None:
        """Forget all in-flight lines (after a reset). The sent-index map is kept."""
        self._pending.clear()
        self._bytes = 0

    def drain(self) -> list[Any]:
        """Like ``clear`` but returns the tags of the lines that were still in flight."""
        tags = [p.tag for p in self._pending]
        self.clear()
        return tags
