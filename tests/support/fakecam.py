"""Fake camera sources: no device is ever opened in tests."""

from __future__ import annotations

from collections.abc import Sequence
from pathlib import Path

import cv2
import numpy as np

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures" / "camera"


class ScriptedCamera:
    """Plays frames, ``None`` and exceptions in order; then ``None`` (or the last item again)."""

    def __init__(
        self, script: Sequence[np.ndarray | Exception | None], repeat_last: bool = False
    ) -> None:
        self.script = list(script)
        self.repeat_last = repeat_last
        self.i = 0
        self.opened = False
        self.closed = False

    def open(self) -> None:
        self.opened = True

    def read(self) -> np.ndarray | None:
        if self.i >= len(self.script):
            if not (self.repeat_last and self.script):
                return None
            item = self.script[-1]
        else:
            item = self.script[self.i]
            self.i += 1
        if isinstance(item, Exception):
            raise item
        return item

    def close(self) -> None:
        self.closed = True


def board_frames() -> list[np.ndarray]:
    return [cv2.imread(str(p), cv2.IMREAD_GRAYSCALE) for p in sorted(FIXTURES.glob("board_*.png"))]
