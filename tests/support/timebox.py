"""Per-test wall-clock bound (no pytest-timeout dependency): SIGALRM where available."""

from __future__ import annotations

import signal
from collections.abc import Iterator
from types import FrameType

import pytest

LIMIT_S = 90


@pytest.fixture(autouse=True)
def timebox() -> Iterator[None]:
    if not hasattr(signal, "SIGALRM"):  # pragma: no cover - Windows
        yield
        return

    def boom(_sig: int, _frame: FrameType | None) -> None:
        raise TimeoutError(f"test exceeded {LIMIT_S} s")

    old = signal.signal(signal.SIGALRM, boom)
    signal.alarm(LIMIT_S)
    try:
        yield
    finally:
        signal.alarm(0)
        signal.signal(signal.SIGALRM, old)
