"""Autosave and crash recovery (D-07): Qt-free store under the data directory.

Each document gets one autosave slot (``autosave/<key>.kerf`` plus a small ``<key>.json`` that
names the source file). Writes are atomic (``save_project`` -> ``atomic_write``). A slot is
offered for recovery when its project is unsaved (no source), the source is gone, or the
autosave is newer than the source file.
"""

from __future__ import annotations

import contextlib
import hashlib
import json
from dataclasses import dataclass
from pathlib import Path

from kerf.core.assets import AssetStore
from kerf.core.atomic import atomic_write
from kerf.core.document import Document
from kerf.core.errors import KerfError
from kerf.core.project import load_project, save_project

META_SCHEMA = 1
MAX_META_BYTES = 16 * 1024
UNTITLED = "untitled"


@dataclass(frozen=True)
class RecoveryOffer:
    key: str
    autosave_path: Path
    source: Path | None
    name: str
    written_at: float  # seconds since the epoch (file time of the autosave)
    source_mtime: float | None


class AutosaveStore:
    def __init__(self, data_dir: Path) -> None:
        self.dir = Path(data_dir) / "autosave"

    @staticmethod
    def key_for(source: Path | None) -> str:
        if source is None:
            return UNTITLED
        digest = hashlib.sha256(str(Path(source).resolve()).encode("utf-8")).hexdigest()
        return digest[:20]

    def _paths(self, key: str) -> tuple[Path, Path]:
        return self.dir / f"{key}.kerf", self.dir / f"{key}.json"

    def write(self, doc: Document, assets: AssetStore, source: Path | None) -> Path:
        key = self.key_for(source)
        proj, meta = self._paths(key)
        try:
            self.dir.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            raise KerfError(f"cannot create autosave folder: {exc}") from exc
        save_project(doc, assets, proj)  # atomic; raises ProjectSaveError
        info = {
            "schema_version": META_SCHEMA,
            "source": str(Path(source).resolve()) if source is not None else None,
            "name": doc.name,
        }
        try:
            atomic_write(meta, (json.dumps(info, sort_keys=True) + "\n").encode("utf-8"))
        except OSError as exc:
            raise KerfError(f"cannot write autosave info: {exc}") from exc
        return proj

    def discard(self, source: Path | None) -> None:
        self.discard_key(self.key_for(source))

    def discard_key(self, key: str) -> None:
        for p in self._paths(key):
            with contextlib.suppress(OSError):
                p.unlink()

    def _read_meta(self, meta: Path) -> tuple[Path | None, str] | None:
        try:
            if meta.stat().st_size > MAX_META_BYTES:
                return None
            data = json.loads(meta.read_text(encoding="utf-8"))
            src = data["source"]
            if data.get("schema_version") != META_SCHEMA or not (
                src is None or isinstance(src, str)
            ):
                return None
            return (Path(src) if src is not None else None), str(data.get("name", ""))[:200]
        except (OSError, ValueError, KeyError, TypeError):
            return None

    def pending(self) -> list[RecoveryOffer]:
        """Recoverable autosaves, newest first."""
        offers: list[RecoveryOffer] = []
        if not self.dir.is_dir():
            return offers
        for meta in sorted(self.dir.glob("*.json")):
            proj = meta.with_suffix(".kerf")
            info = self._read_meta(meta)
            if info is None or not proj.is_file():
                continue
            source, name = info
            written = proj.stat().st_mtime
            src_mtime: float | None = None
            if source is not None:
                with contextlib.suppress(OSError):
                    src_mtime = source.stat().st_mtime
                if src_mtime is not None and src_mtime >= written:
                    continue  # the saved file is at least as new: nothing to recover
            offers.append(RecoveryOffer(meta.stem, proj, source, name, written, src_mtime))
        offers.sort(key=lambda o: o.written_at, reverse=True)
        return offers

    def load(self, offer: RecoveryOffer) -> tuple[Document, AssetStore]:
        return load_project(offer.autosave_path)
