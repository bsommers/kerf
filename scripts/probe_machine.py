"""Read-only GRBL probe (Task 2): record what the machine reports about itself.

Usage: python scripts/probe_machine.py --port /dev/ttyUSB0 -o docs/hardware/a5-probe.json

It sends only ``$I``, ``$$``, ``$G`` and ``?``: no motion, no ``$n=`` writes, no soft reset.
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

from kerf.core.atomic import atomic_write
from kerf.core.errors import KerfError
from kerf.grbl.protocol import (
    Error,
    GrblMsg,
    Ok,
    Setting,
    Status,
    Welcome,
    parse_line,
)
from kerf.grbl.transport import Transport, open_transport

READ_SLICE_S = 0.1
MAX_REPLY_LINES = 500


class ProbeError(KerfError):
    """The device did not answer like a GRBL board."""


def _read_until(
    transport: Transport, timeout_s: float, done: Callable[[GrblMsg], bool]
) -> list[tuple[str, GrblMsg]]:
    """Lines up to and including the first one ``done`` accepts; all of them on timeout."""
    got: list[tuple[str, GrblMsg]] = []
    end = time.monotonic() + timeout_s
    while time.monotonic() < end and len(got) < MAX_REPLY_LINES:
        line = transport.readline(READ_SLICE_S)
        if line is None:
            continue
        msg = parse_line(line)
        got.append((line.strip(), msg))
        if done(msg):
            break
    return got


def _ask(transport: Transport, command: str, timeout_s: float) -> list[tuple[str, GrblMsg]]:
    transport.write(f"{command}\n".encode("ascii"))
    got = _read_until(transport, timeout_s, lambda m: isinstance(m, Ok | Error))
    if not got or not isinstance(got[-1][1], Ok):
        reply = got[-1][0] if got else "nothing"
        raise ProbeError(f"{command} was not accepted (got: {reply!r}); is this a GRBL board?")
    return got[:-1]


def probe(transport: Transport, *, timeout_s: float = 3.0) -> dict[str, Any]:
    """Query an already open transport. Raises ProbeError if it is not GRBL."""
    greeting = _read_until(transport, timeout_s, lambda m: isinstance(m, Welcome))
    banner = next((s for s, m in greeting if isinstance(m, Welcome)), None)
    # $I first: a device that is not GRBL gets this one line and nothing else.
    build_info = [s for s, _ in _ask(transport, "$I", timeout_s) if s.startswith("[")]
    settings = {m.n: m.value for _, m in _ask(transport, "$$", timeout_s) if isinstance(m, Setting)}
    parser_state = next(
        (s for s, _ in _ask(transport, "$G", timeout_s) if s.startswith("[GC:")), None
    )
    transport.write_realtime(b"?")
    reports = _read_until(transport, timeout_s, lambda m: isinstance(m, Status))
    status = next((s for s, m in reports if isinstance(m, Status)), None)
    return {
        "banner": banner,
        "settings": {str(n): v for n, v in sorted(settings.items())},
        "build_info": build_info,
        "parser_state": parser_state,
        "status": status,
    }


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Read-only GRBL probe: $I, $$, $G and ? only.")
    ap.add_argument("--port", required=True, help="serial port of the laser")
    ap.add_argument("--baud", type=int, default=115200)
    ap.add_argument("--timeout", type=float, default=3.0, help="seconds to wait for each reply")
    ap.add_argument("-o", "--output", type=Path, required=True, help="JSON file to write")
    args = ap.parse_args(argv)
    transport = open_transport(args.port, args.baud)
    try:
        transport.open()
        data = probe(transport, timeout_s=args.timeout)
        args.output.parent.mkdir(parents=True, exist_ok=True)
        atomic_write(args.output, (json.dumps(data, indent=2) + "\n").encode("utf-8"))
    except (KerfError, OSError) as exc:
        print(f"probe failed: {exc}", file=sys.stderr)
        return 1
    finally:
        transport.close()
    print(f"wrote {args.output}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
