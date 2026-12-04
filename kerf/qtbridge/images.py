"""QImage <-> numpy uint8 grayscale conversion."""

from __future__ import annotations

import numpy as np
from numpy.typing import NDArray
from PySide6.QtGui import QImage


def gray_to_qimage(arr: NDArray[np.uint8]) -> QImage:
    """An independent (copied) Grayscale8 QImage of a 2-D uint8 array."""
    if arr.ndim != 2 or arr.dtype != np.uint8:
        raise ValueError("expected a 2-D uint8 array")
    h, w = arr.shape
    data = np.ascontiguousarray(arr)
    return QImage(data.data, w, h, w, QImage.Format.Format_Grayscale8).copy()


def qimage_to_gray(img: QImage) -> NDArray[np.uint8]:
    """Any QImage as a 2-D uint8 array (alpha is composited by Qt's grayscale conversion)."""
    g = img.convertToFormat(QImage.Format.Format_Grayscale8)
    w, h, stride = g.width(), g.height(), g.bytesPerLine()
    if w == 0 or h == 0:
        return np.zeros((h, w), dtype=np.uint8)
    buf = np.frombuffer(g.constBits(), dtype=np.uint8, count=stride * h)
    return buf.reshape(h, stride)[:, :w].copy()
