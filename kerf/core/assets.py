"""Content-addressed store for raster images embedded in a project."""

from __future__ import annotations

import hashlib
import io
import warnings
from collections.abc import Iterator

import numpy as np
from numpy.typing import NDArray
from PIL import Image

from kerf.core.errors import AssetError

MAX_PIXELS = 100_000_000
_PNG_MAGIC = b"\x89PNG\r\n\x1a\n"
_JPEG_MAGIC = b"\xff\xd8\xff"


def detect_ext(data: bytes) -> str:
    """Return ``"png"`` or ``"jpg"`` from magic bytes, else raise AssetError."""
    if data.startswith(_PNG_MAGIC):
        return "png"
    if data.startswith(_JPEG_MAGIC):
        return "jpg"
    raise AssetError("unsupported image type (only PNG and JPEG are accepted)")


class AssetStore:
    """In-memory sha256-addressed image bytes."""

    def __init__(self) -> None:
        self._data: dict[str, bytes] = {}
        self._ext: dict[str, str] = {}

    def put(self, data: bytes) -> str:
        ext = detect_ext(data)
        try:
            with warnings.catch_warnings():
                warnings.simplefilter("ignore")
                with Image.open(io.BytesIO(data)) as im:  # header only; no decode
                    w, h = im.size
        except Exception as exc:  # Pillow raises many types, incl. decompression-bomb
            raise AssetError(f"cannot read image header: {exc}") from exc
        if w * h > MAX_PIXELS:
            raise AssetError(f"image has {w * h} pixels (limit {MAX_PIXELS})")
        sha = hashlib.sha256(data).hexdigest()
        self._data[sha] = bytes(data)
        self._ext[sha] = ext
        return sha

    def bytes(self, sha: str) -> bytes:
        try:
            return self._data[sha]
        except KeyError:
            raise KeyError(f"unknown asset {sha}") from None

    def ext(self, sha: str) -> str:
        self.bytes(sha)
        return self._ext[sha]

    def read(self, sha: str) -> NDArray[np.uint8]:
        """Decode to grayscale uint8, compositing any alpha onto white."""
        raw = self.bytes(sha)
        try:
            with warnings.catch_warnings():
                warnings.simplefilter("ignore")
                with Image.open(io.BytesIO(raw)) as im:
                    im.load()
                    has_alpha = im.mode in ("RGBA", "LA", "PA") or "transparency" in im.info
                    if has_alpha:
                        rgba = im.convert("RGBA")
                        bg = Image.new("RGBA", rgba.size, (255, 255, 255, 255))
                        gray = Image.alpha_composite(bg, rgba).convert("L")
                    else:
                        gray = im.convert("L")
        except Exception as exc:
            raise AssetError(f"cannot decode image {sha}: {exc}") from exc
        return np.asarray(gray, dtype=np.uint8).copy()

    def __contains__(self, sha: object) -> bool:
        return sha in self._data

    def ids(self) -> list[str]:
        return sorted(self._data)

    def __iter__(self) -> Iterator[str]:
        return iter(self.ids())

    def __len__(self) -> int:
        return len(self._data)
