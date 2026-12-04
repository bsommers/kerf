"""`.kerf` project files: a hardened, deterministic zip of project.json plus image assets."""

from __future__ import annotations

import copy
import hashlib
import io
import json
import re
import stat
import zipfile
from pathlib import Path
from typing import Any, Final

from pydantic import ValidationError

from kerf.core.assets import AssetStore
from kerf.core.atomic import atomic_write
from kerf.core.document import SCHEMA_VERSION, Document, JobSettings
from kerf.core.errors import (
    AssetError,
    ProjectLoadError,
    ProjectSaveError,
    SchemaVersionError,
)

MEMBER_RE: Final = re.compile(r"project\.json|assets/[0-9a-f]{64}\.(?:png|jpg)")
MAX_MEMBERS: Final = 10_001
MAX_TOTAL_BYTES: Final = 512 * 1024 * 1024
MAX_JSON_BYTES: Final = 64 * 1024 * 1024
_FIXED_TIME: Final = (1980, 1, 1, 0, 0, 0)
_CHUNK: Final = 1024 * 1024
_KINDS: Final = frozenset({"rect", "ellipse", "polygon", "path", "text", "image"})


def format_loc(loc: tuple[int | str, ...]) -> str:
    out = ""
    for part in loc:
        if isinstance(part, int):
            out += f"[{part}]"
        else:
            out += f".{part}" if out else str(part)
    return out


def migrate(raw: dict[str, Any]) -> dict[str, Any]:
    """Upgrade raw project JSON to the current schema (returns a new dict)."""
    version = raw.get("schema_version")
    if isinstance(version, bool) or not isinstance(version, int):
        raise ProjectLoadError("schema_version missing or not an integer", "schema_version")
    if version > SCHEMA_VERSION:
        raise SchemaVersionError(
            f"project schema_version {version} is newer than supported {SCHEMA_VERSION}",
            "schema_version",
        )
    if version < 0:
        raise ProjectLoadError(f"unknown schema_version {version}", "schema_version")
    out = copy.deepcopy(raw)
    if version == 0:
        out.setdefault("job", JobSettings().model_dump(mode="json"))
        layers = out.get("layers")
        if isinstance(layers, list):
            for layer in layers:
                st = layer.get("settings") if isinstance(layer, dict) else None
                if isinstance(st, dict) and "dpi" in st:
                    dpi = st.pop("dpi")
                    if (
                        "line_interval_mm" not in st
                        and isinstance(dpi, int | float)
                        and not isinstance(dpi, bool)
                        and dpi > 0
                    ):
                        st["line_interval_mm"] = 25.4 / dpi
        out["schema_version"] = 1
    return out


def parse_document(raw: object) -> Document:
    """Migrate and validate raw JSON; every failure is a ProjectLoadError with a JSON path."""
    if not isinstance(raw, dict):
        raise ProjectLoadError("project.json must be a JSON object", "$")
    data = migrate(raw)
    try:
        return Document.model_validate(data)
    except ValidationError as exc:
        err = exc.errors()[0]
        loc = tuple(err["loc"])
        # drop the discriminated-union tag pydantic inserts after the shape index
        if len(loc) > 2 and loc[0] == "shapes" and isinstance(loc[2], str) and loc[2] in _KINDS:
            loc = loc[:2] + loc[3:]
        msg = str(err["msg"]).removeprefix("Value error, ")
        where = format_loc(loc) or "$"
        # model-validator messages already lead with their own JSON path
        if not loc and re.match(r"[\w\[\]\.]+: ", msg):
            where, msg = msg.split(": ", 1)
        raise ProjectLoadError(msg, where) from exc


def _canonical_json(doc: Document) -> bytes:
    payload = doc.model_dump(mode="json")
    return json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=True).encode()


def _zinfo(name: str) -> zipfile.ZipInfo:
    zi = zipfile.ZipInfo(name, date_time=_FIXED_TIME)
    zi.compress_type = zipfile.ZIP_DEFLATED
    zi.create_system = 3
    zi.external_attr = (stat.S_IFREG | 0o644) << 16
    return zi


def save_project(doc: Document, assets: AssetStore, path: Path) -> None:
    """Atomically write ``doc`` and the assets it references; output is byte-deterministic."""
    members: dict[str, bytes] = {"project.json": _canonical_json(doc)}
    for sha in doc.image_assets():
        if sha not in assets:
            raise ProjectSaveError(f"asset {sha} referenced by the document is missing")
        members[f"assets/{sha}.{assets.ext(sha)}"] = assets.bytes(sha)
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        for name in sorted(members):
            zf.writestr(_zinfo(name), members[name], zipfile.ZIP_DEFLATED, 6)
    try:
        atomic_write(Path(path), buf.getvalue())
    except OSError as exc:
        raise ProjectSaveError(f"cannot save {Path(path).name}: {exc}") from exc


def _entry_count(fh: io.BufferedReader) -> int:
    """Cheap pre-check of the archive's entry count from the end-of-central-directory record."""
    fh.seek(0, 2)
    size = fh.tell()
    fh.seek(max(0, size - 65_557))
    tail = fh.read()
    pos = tail.rfind(b"PK\x05\x06")
    if pos < 0 or len(tail) < pos + 12:
        raise ProjectLoadError("not a zip archive")
    return int.from_bytes(tail[pos + 10 : pos + 12], "little")


def _read_member(zf: zipfile.ZipFile, info: zipfile.ZipInfo, limit: int) -> bytes:
    """Read a member, counting real decompressed bytes (headers are not trusted)."""
    chunks: list[bytes] = []
    total = 0
    try:
        with zf.open(info) as src:
            while True:
                chunk = src.read(_CHUNK)
                if not chunk:
                    break
                total += len(chunk)
                if total > limit:
                    raise ProjectLoadError("member exceeds size limit", info.filename)
                chunks.append(chunk)
    except (zipfile.BadZipFile, EOFError, OSError, zipfile.LargeZipFile, RuntimeError) as exc:
        raise ProjectLoadError(f"corrupt member: {exc}", info.filename) from exc
    return b"".join(chunks)


def _check_members(infos: list[zipfile.ZipInfo]) -> None:
    if len(infos) > MAX_MEMBERS:
        raise ProjectLoadError(f"too many members ({len(infos)})")
    if sum(i.file_size for i in infos) > MAX_TOTAL_BYTES:
        raise ProjectLoadError("declared uncompressed size exceeds limit")
    seen: set[str] = set()
    for info in infos:
        name = info.filename
        if not MEMBER_RE.fullmatch(name):
            raise ProjectLoadError("member name not allowed", name)
        if name in seen:
            raise ProjectLoadError("duplicate member", name)
        seen.add(name)
        mode = info.external_attr >> 16
        if stat.S_IFMT(mode) not in (0, stat.S_IFREG):
            raise ProjectLoadError("non-regular (e.g. symlink) member", name)
    if "project.json" not in seen:
        raise ProjectLoadError("project.json missing", "project.json")


def load_project(path: Path) -> tuple[Document, AssetStore]:
    """Load a project; never extracts to disk. Raises ProjectLoadError/SchemaVersionError."""
    path = Path(path)
    try:
        with path.open("rb") as fh:
            if _entry_count(fh) > MAX_MEMBERS:
                raise ProjectLoadError(f"too many members (>{MAX_MEMBERS - 1})")
            fh.seek(0)
            with zipfile.ZipFile(fh) as zf:
                return _load(zf)
    except zipfile.BadZipFile as exc:
        raise ProjectLoadError(f"not a valid zip archive: {exc}") from exc
    except OSError as exc:
        raise ProjectLoadError(f"cannot read project: {exc}") from exc


def _load(zf: zipfile.ZipFile) -> tuple[Document, AssetStore]:
    infos = zf.infolist()
    _check_members(infos)
    by_name = {i.filename: i for i in infos}
    budget = MAX_TOTAL_BYTES
    raw_json = _read_member(zf, by_name["project.json"], MAX_JSON_BYTES)
    budget -= len(raw_json)
    try:
        raw = json.loads(raw_json)
    except (ValueError, RecursionError) as exc:
        raise ProjectLoadError(f"invalid JSON: {exc}", "project.json") from exc
    doc = parse_document(raw)

    store = AssetStore()
    for name in sorted(by_name):
        if name == "project.json":
            continue
        data = _read_member(zf, by_name[name], budget)
        budget -= len(data)
        expected = name.split("/", 1)[1].split(".", 1)[0]
        if hashlib.sha256(data).hexdigest() != expected:
            raise ProjectLoadError("asset content does not match its sha256 name", name)
        try:
            store.put(data)
        except AssetError as exc:
            raise ProjectLoadError(str(exc), name) from exc
    for i, shape in enumerate(doc.shapes):
        if shape.kind == "image" and shape.asset not in store:
            raise ProjectLoadError(f"asset {shape.asset} is missing", f"shapes[{i}].asset")
    return doc, store
