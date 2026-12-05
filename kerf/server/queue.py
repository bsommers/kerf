"""Persistent job queue of the server (A28): `<data>/server/queue/<job-id>/`.

Submitted projects are untrusted. They are size-checked, written to a private temp file under the
queue directory and loaded with the normal schema loader before they are kept. Job ids are
generated here (32 hex digits) and every id from a client is checked against that form before it
touches a path. Writes are atomic (temp file + ``os.replace``).
"""

from __future__ import annotations

import contextlib
import json
import logging
import os
import re
import tempfile
import threading
import time
import uuid
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Final

from kerf.app.services import UsageError
from kerf.core.assets import AssetStore
from kerf.core.atomic import atomic_write
from kerf.core.document import Document
from kerf.core.errors import KerfError, ProjectLoadError
from kerf.core.project import load_project

log = logging.getLogger(__name__)

MAX_QUEUED: Final = 32  # jobs waiting (queued or confirmed)
MAX_HISTORY: Final = 32  # finished jobs kept for `queue`; older ones are pruned
MAX_JOB_BYTES: Final = 64 * 1024 * 1024
MAX_JOB_JSON: Final = 64 * 1024
MAX_NAME: Final = 128
JOB_ID: Final = re.compile(r"[0-9a-f]{32}")
ORIGINS: Final = frozenset({"absolute", "user", "current"})
ANCHORS: Final = frozenset({"tl", "tc", "tr", "ml", "mc", "mr", "bl", "bc", "br"})

QUEUED, CONFIRMED, RUNNING = "queued", "confirmed", "running"
DONE, FAILED, STOPPED, CANCELLED, INTERRUPTED = (
    "done",
    "failed",
    "stopped",
    "cancelled",
    "interrupted",
)
WAITING: Final = frozenset({QUEUED, CONFIRMED})
STATES: Final = frozenset({QUEUED, CONFIRMED, RUNNING, DONE, FAILED, STOPPED, CANCELLED,
                           INTERRUPTED})  # fmt: skip


class QueueFull(KerfError):  # noqa: N818 - reads naturally
    """The queue already holds ``MAX_QUEUED`` waiting jobs."""


class UnknownJob(KerfError):  # noqa: N818 - reads naturally
    """No job with that id."""


@dataclass
class JobRecord:
    id: str
    name: str
    state: str
    seq: int
    submitted_at: float
    size: int
    origin: str | None = None
    anchor: str | None = None
    reason: str = ""
    lines: int = 0
    acked: int = 0
    updated_at: float = field(default_factory=time.time)

    def public(self) -> dict[str, Any]:
        return asdict(self)


def check_job_id(value: object) -> str:
    if not isinstance(value, str) or not JOB_ID.fullmatch(value):
        raise UsageError("job must be a job id (32 hex digits)")
    return value


def clean_name(value: object) -> str:
    if value is None:
        return "job"
    if not isinstance(value, str):
        raise UsageError("name must be a string")
    text = "".join(ch if ch.isprintable() else " " for ch in value).strip()
    return text[:MAX_NAME] or "job"


def clean_options(value: object) -> tuple[str | None, str | None]:
    if value is None:
        return None, None
    if not isinstance(value, dict):
        raise UsageError("options must be an object")
    extra = set(value) - {"origin", "anchor"}
    if extra:
        raise UsageError(f"unknown option(s): {', '.join(sorted(str(x) for x in extra))}")
    origin, anchor = value.get("origin"), value.get("anchor")
    if origin is not None and origin not in ORIGINS:
        raise UsageError("origin must be absolute, user or current")
    if anchor is not None and anchor not in ANCHORS:
        raise UsageError("anchor must be one of tl tc tr ml mc mr bl bc br")
    return origin, anchor


def _record_from(raw: object, job_id: str) -> JobRecord:
    if not isinstance(raw, dict):
        raise ValueError("job.json is not an object")
    rec = JobRecord(
        id=str(raw["id"]),
        name=clean_name(raw.get("name")),
        state=str(raw["state"]),
        seq=int(raw["seq"]),
        submitted_at=float(raw["submitted_at"]),
        size=int(raw["size"]),
        origin=raw.get("origin"),
        anchor=raw.get("anchor"),
        reason=str(raw.get("reason", ""))[:500],
        lines=int(raw.get("lines", 0)),
        acked=int(raw.get("acked", 0)),
        updated_at=float(raw.get("updated_at", 0.0)),
    )
    if rec.id != job_id or rec.state not in STATES:
        raise ValueError("job.json does not match its directory")
    clean_options({"origin": rec.origin, "anchor": rec.anchor})
    return rec


def _private_dir(path: Path) -> Path:
    path.mkdir(mode=0o700, parents=True, exist_ok=True)
    if path.is_symlink() or not path.is_dir():
        raise KerfError(f"{path.name} is not a directory")
    with contextlib.suppress(OSError):
        path.chmod(0o700)
    return path


class JobQueue:
    """Thread-safe store of job records. Loading clears confirmations and marks running jobs
    ``interrupted`` (a job that was running when the server died is never resumed)."""

    def __init__(self, root: Path) -> None:
        self.root = _private_dir(Path(root))
        self._incoming = _private_dir(self.root / ".incoming")
        self._lock = threading.RLock()
        self._jobs: dict[str, JobRecord] = {}
        self._seq = 0
        self._load()

    # -- persistence ---------------------------------------------------------------------
    def _load(self) -> None:
        for leftover in self._incoming.iterdir():
            with contextlib.suppress(OSError):
                leftover.unlink()
        for d in sorted(self.root.iterdir()):
            if not JOB_ID.fullmatch(d.name) or d.is_symlink() or not d.is_dir():
                continue
            meta = d / "job.json"
            try:
                if meta.is_symlink() or meta.stat().st_size > MAX_JOB_JSON:
                    raise ValueError("job.json too large or not a file")
                rec = _record_from(json.loads(meta.read_text(encoding="utf-8")), d.name)
            except (OSError, ValueError, KeyError, TypeError, UsageError) as exc:
                log.warning("skipping unreadable queued job %s: %s", d.name, type(exc).__name__)
                continue
            if rec.state == RUNNING:
                rec.state, rec.reason = INTERRUPTED, "the server stopped while it was running"
            elif rec.state == CONFIRMED:
                rec.state, rec.reason = QUEUED, "confirmation cleared by a restart"
            self._jobs[rec.id] = rec
            self._seq = max(self._seq, rec.seq)
            self._write(rec)

    def _dir(self, job_id: str) -> Path:
        return self.root / check_job_id(job_id)

    def _write(self, rec: JobRecord) -> None:
        rec.updated_at = time.time()
        body = json.dumps(rec.public(), indent=2, sort_keys=True) + "\n"
        atomic_write(self._dir(rec.id) / "job.json", body.encode("utf-8"))

    # -- queries -------------------------------------------------------------------------
    def get(self, job_id: object) -> JobRecord:
        jid = check_job_id(job_id)
        with self._lock:
            rec = self._jobs.get(jid)
            if rec is None:
                raise UnknownJob(f"no job {jid}")
            return rec

    def records(self) -> list[JobRecord]:
        with self._lock:
            return sorted(self._jobs.values(), key=lambda r: r.seq)

    def waiting(self) -> int:
        with self._lock:
            return sum(1 for r in self._jobs.values() if r.state in WAITING)

    def load(self, job_id: str) -> tuple[Document, AssetStore]:
        return load_project(self._dir(job_id) / "project.kerf")

    def project_bytes(self, job_id: str) -> bytes:
        return (self._dir(job_id) / "project.kerf").read_bytes()

    # -- changes -------------------------------------------------------------------------
    def submit(
        self, data: bytes, name: str, origin: str | None = None, anchor: str | None = None
    ) -> JobRecord:
        """Validate ``data`` as a project and queue it; raises ``ProjectLoadError`` if hostile."""
        if not data:
            raise UsageError("the project is empty")
        if len(data) + MAX_JOB_JSON > MAX_JOB_BYTES:
            raise KerfError(f"the project is larger than {MAX_JOB_BYTES // (1024 * 1024)} MiB")
        with self._lock:
            if self.waiting() >= MAX_QUEUED:
                raise QueueFull(f"the queue is full ({MAX_QUEUED} jobs waiting)")
        fd, tmp_name = tempfile.mkstemp(dir=self._incoming, prefix="p-", suffix=".kerf")
        tmp = Path(tmp_name)
        try:
            try:
                view = memoryview(data)
                while view:
                    view = view[os.write(fd, view) :]
                os.fsync(fd)
            finally:
                os.close(fd)
            load_project(tmp)  # schema-validated; raises ProjectLoadError/SchemaVersionError
            with self._lock:
                if self.waiting() >= MAX_QUEUED:
                    raise QueueFull(f"the queue is full ({MAX_QUEUED} jobs waiting)")
                jid = uuid.uuid4().hex
                d = self.root / jid
                d.mkdir(mode=0o700)
                os.replace(tmp, d / "project.kerf")
                self._seq += 1
                rec = JobRecord(jid, name, QUEUED, self._seq, time.time(), len(data), origin,
                                anchor)  # fmt: skip
                self._jobs[jid] = rec
                self._write(rec)
                self._prune()
                return rec
        finally:
            with contextlib.suppress(OSError):
                tmp.unlink()

    def update(self, rec: JobRecord, **changes: Any) -> JobRecord:
        with self._lock:
            for k, v in changes.items():
                setattr(rec, k, v)
            if rec.id in self._jobs:
                self._write(rec)
            return rec

    def remove(self, job_id: str) -> None:
        with self._lock:
            d = self._dir(job_id)
            self._jobs.pop(job_id, None)
            for name in ("project.kerf", "job.json"):
                with contextlib.suppress(FileNotFoundError):
                    (d / name).unlink()
            with contextlib.suppress(OSError):
                d.rmdir()

    def _prune(self) -> None:
        finished = [r for r in self.records() if r.state not in WAITING | {RUNNING}]
        for rec in finished[: max(0, len(finished) - MAX_HISTORY)]:
            self.remove(rec.id)


__all__ = [
    "MAX_JOB_BYTES",
    "MAX_QUEUED",
    "JobQueue",
    "JobRecord",
    "ProjectLoadError",
    "QueueFull",
    "UnknownJob",
    "check_job_id",
    "clean_name",
    "clean_options",
]
