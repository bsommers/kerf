"""BatchRunner: run ``.kerfbatch.toml`` jobs sequentially with crash-safe, resumable state."""

from __future__ import annotations

import contextlib
import hashlib
import json
import tomllib
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Annotated, Any, Final, Literal

from pydantic import Field, ValidationError

from kerf.app.services import (
    JobOptions,
    JobService,
    MachineFault,
    check_cancelled,
    wait_job,
)
from kerf.core.assets import AssetStore
from kerf.core.atomic import atomic_write
from kerf.core.document import Document, KerfModel
from kerf.core.errors import BatchError, KerfError, ProjectLoadError, SafetyAckRequired
from kerf.core.geometry import Pt
from kerf.core.project import load_project

BATCH_SCHEMA = 1
STATE_SCHEMA = 1
MAX_BATCH_BYTES = 256 * 1024  # a hostile or runaway batch file is refused before parsing
MAX_BATCH_JOBS = 500


class JobSpec(KerfModel):
    project: str
    copies: Annotated[int, Field(ge=1, le=10_000)] = 1
    origin_mode: Literal["absolute", "user_origin", "current_position"] | None = None
    prompt: str | None = None


class BatchFile(KerfModel):
    schema_version: Literal[1]
    machine: str | None = None
    port: str | None = None
    job: Annotated[list[JobSpec], Field(min_length=1, max_length=MAX_BATCH_JOBS)]


@dataclass
class LoadedJob:
    spec: JobSpec
    path: Path
    doc: Document
    assets: AssetStore


@dataclass
class Batch:
    path: Path
    sha256: str
    machine: str | None
    port: str | None
    jobs: list[LoadedJob] = field(default_factory=list)


@dataclass
class BatchReport:
    completed: list[tuple[int, int]]
    executed: int = 0
    aborted: bool = False
    failed: dict[str, str] = field(default_factory=dict)


def state_path(batch_path: Path) -> Path:
    return batch_path.with_suffix(".state.json")


def _check_relative(batch_dir: Path, name: str) -> Path:
    if not name or "\x00" in name:
        raise BatchError("job project path is empty or invalid")
    rel = Path(name)
    if rel.is_absolute() or rel.drive or rel.anchor:
        raise BatchError(f"project path {name!r} must be relative to the batch file")
    full = (batch_dir / rel).resolve()
    try:
        full.relative_to(batch_dir.resolve())
    except ValueError as exc:
        raise BatchError(f"project path {name!r} leaves the batch directory") from exc
    return full


def _contained(batch_dir: Path, name: str) -> Path:
    full = _check_relative(batch_dir, name)
    if not full.is_file():
        raise BatchError(f"project {name!r} not found next to the batch file")
    return full


def read_batch_file(path: Path) -> tuple[BatchFile, bytes]:
    """Parse and validate a batch file without loading its projects. Raises BatchError."""
    path = Path(path)
    try:
        with path.open("rb") as fh:
            raw = fh.read(MAX_BATCH_BYTES + 1)
    except OSError as exc:
        raise BatchError(f"cannot read batch file: {exc}") from exc
    if len(raw) > MAX_BATCH_BYTES:
        raise BatchError(f"batch file is larger than {MAX_BATCH_BYTES // 1024} KiB; refused")
    try:
        data: dict[str, Any] = tomllib.loads(raw.decode("utf-8"))
    except (tomllib.TOMLDecodeError, UnicodeDecodeError, RecursionError) as exc:
        raise BatchError(f"invalid batch file: {exc}") from exc
    version = data.get("schema_version")
    if version != BATCH_SCHEMA:
        raise BatchError(
            f"unsupported batch schema_version {version!r} (supported: {BATCH_SCHEMA})"
        )
    try:
        parsed = BatchFile.model_validate(data)
    except ValidationError as exc:
        err = exc.errors()[0]
        where = ".".join(str(p) for p in err["loc"])
        raise BatchError(f"invalid batch file at {where}: {err['msg']}") from exc
    return parsed, raw


def _toml_str(value: str) -> str:
    out = ['"']
    for ch in value:
        if ch in '"\\':
            out.append("\\" + ch)
        elif ord(ch) < 0x20 or ord(ch) == 0x7F:
            out.append(f"\\u{ord(ch):04x}")
        else:
            out.append(ch)
    out.append('"')
    return "".join(out)


def dump_batch(parsed: BatchFile) -> bytes:
    """Serialise a validated ``BatchFile`` as TOML (deterministic key order)."""
    lines = [f"schema_version = {BATCH_SCHEMA}"]
    if parsed.machine is not None:
        lines.append(f"machine = {_toml_str(parsed.machine)}")
    if parsed.port is not None:
        lines.append(f"port = {_toml_str(parsed.port)}")
    for job in parsed.job:
        lines += ["", "[[job]]", f"project = {_toml_str(job.project)}", f"copies = {job.copies}"]
        if job.origin_mode is not None:
            lines.append(f"origin_mode = {_toml_str(job.origin_mode)}")
        if job.prompt is not None:
            lines.append(f"prompt = {_toml_str(job.prompt)}")
    return ("\n".join(lines) + "\n").encode("utf-8")


def write_batch_file(path: Path, parsed: BatchFile) -> None:
    """Validate ``parsed`` (project paths contained, schema) and write it atomically."""
    path = Path(path)
    parsed = BatchFile.model_validate(parsed.model_dump())
    for spec in parsed.job:
        _check_relative(path.parent, spec.project)
    data = dump_batch(parsed)
    if len(data) > MAX_BATCH_BYTES:
        raise BatchError("batch is too large to save")
    try:
        atomic_write(path, data)
    except OSError as exc:
        raise BatchError(f"cannot save batch file: {exc}") from exc


def load_batch(path: Path) -> Batch:
    """Parse and validate a batch file and load every project. Raises BatchError; no motion."""
    path = Path(path)
    parsed, raw = read_batch_file(path)
    batch = Batch(path, hashlib.sha256(raw).hexdigest(), parsed.machine, parsed.port)
    for spec in parsed.job:
        full = _contained(path.parent, spec.project)
        try:
            doc, assets = load_project(full)
        except ProjectLoadError as exc:
            raise BatchError(f"project {spec.project!r}: {exc}") from exc
        batch.jobs.append(LoadedJob(spec, full, doc, assets))
    return batch


BETWEEN_COPIES: Final = (
    "Before the next copy: the material is placed, the work area is clear, air assist is on, "
    "and you are watching the laser."
)


def between_copies_message(
    prompt: str | None, job_index: int, copy_index: int, copies: int, *, pause: bool
) -> str | None:
    """The question asked before a copy, or ``None`` when the copy may start without one.

    The first copy of a run needs no pause (the operator just started it) unless the batch
    file asks for one; every later copy always gets one.
    """
    if not pause and prompt is None:
        return None
    where = f"Job {job_index + 1}, copy {copy_index + 1} of {copies}."
    parts = [where] + ([prompt] if prompt else []) + ([BETWEEN_COPIES] if pause else [])
    return "\n".join(parts)


@dataclass(frozen=True)
class BatchEvent:
    """Where the run is. ``kind`` is ``"waiting"`` (at the between-copies pause, before the
    question is asked) or ``"copy"`` (the copy is about to start). Indexes are 0-based;
    ``project`` is the file name only."""

    kind: Literal["waiting", "copy"]
    job_index: int
    jobs: int
    project: str
    copy_index: int
    copies: int


class BatchRunner:
    def __init__(
        self,
        batch_path: Path,
        job_service: JobService,
        prompt: Callable[[str], bool],
        *,
        confirm_safety: bool = False,
        on_event: Callable[[BatchEvent], None] | None = None,
        cancelled: Callable[[], bool] | None = None,
    ) -> None:
        self.on_event = on_event
        self.cancelled = cancelled
        self.batch_path = Path(batch_path)
        self.jobs = job_service
        self.prompt = prompt
        self.confirm_safety = confirm_safety

    def _emit(self, kind: Literal["waiting", "copy"], batch: Batch, ji: int, ci: int) -> None:
        """Report progress; a failing observer is ignored so it can never break the batch."""
        if self.on_event is None:
            return
        job = batch.jobs[ji]
        with contextlib.suppress(Exception):  # progress display only; the run must go on
            self.on_event(BatchEvent(kind, ji, len(batch.jobs), job.path.name, ci, job.spec.copies))

    # -- state ------------------------------------------------------------------------
    def _read_state(self, batch: Batch) -> set[tuple[int, int]]:
        sp = state_path(self.batch_path)
        try:
            raw = json.loads(sp.read_text(encoding="utf-8"))
        except FileNotFoundError as exc:
            raise BatchError("nothing to resume: no state file for this batch") from exc
        except (OSError, ValueError) as exc:
            raise BatchError(f"cannot read batch state: {exc}") from exc
        if not isinstance(raw, dict) or raw.get("schema_version") != STATE_SCHEMA:
            raise BatchError("batch state file has an unsupported format")
        if raw.get("batch_sha256") != batch.sha256:
            raise BatchError("the batch file changed since the partial run; resume refused")
        done: set[tuple[int, int]] = set()
        try:
            for ji, ci in raw["completed"]:
                if not (
                    isinstance(ji, int)
                    and isinstance(ci, int)
                    and 0 <= ji < len(batch.jobs)
                    and 0 <= ci < batch.jobs[ji].spec.copies
                ):
                    raise BatchError("batch state lists a copy that is not in the batch file")
                done.add((ji, ci))
        except (KeyError, TypeError, ValueError) as exc:
            raise BatchError("batch state file is malformed") from exc
        return done

    def _write_state(
        self, batch: Batch, done: set[tuple[int, int]], failed: dict[str, str]
    ) -> None:
        doc = {
            "schema_version": STATE_SCHEMA,
            "batch_sha256": batch.sha256,
            "completed": sorted([ji, ci] for ji, ci in done),
            "failed": failed,
        }
        atomic_write(
            state_path(self.batch_path), (json.dumps(doc, indent=2, sort_keys=True) + "\n").encode()
        )

    # -- run --------------------------------------------------------------------------
    def run(self, resume: bool = False) -> BatchReport:
        if not self.confirm_safety:
            raise SafetyAckRequired("batch requires --confirm-safety; nothing was sent")
        batch = load_batch(self.batch_path)  # validates everything before any motion
        done = self._read_state(batch) if resume else set()
        failed: dict[str, str] = {}
        report = BatchReport(sorted(done), failed=failed)
        self._write_state(batch, done, failed)
        burned_any = False  # a copy already ran in this invocation
        for ji, job in enumerate(batch.jobs):
            snapshot: Pt | None = None
            first_in_run = True
            opts = JobOptions(origin_mode=job.spec.origin_mode)
            current = (job.spec.origin_mode or job.doc.job.origin_mode) == "current_position"
            for ci in range(job.spec.copies):
                if (ji, ci) in done:
                    continue
                check_cancelled(self.cancelled)  # before asking about another copy
                # Owner decision 2026-12-05: always pause before every copy after the first,
                # whatever the batch file says; the file's own prompt joins the same question.
                message = between_copies_message(
                    job.spec.prompt, ji, ci, job.spec.copies, pause=burned_any
                )
                if message is not None:
                    self._emit("waiting", batch, ji, ci)
                proceed = message is None or self.prompt(message)
                check_cancelled(self.cancelled)  # before go_to moves the head
                if not proceed:
                    report.aborted = True
                    report.completed = sorted(done)
                    self._write_state(batch, done, failed)
                    return report
                if current:
                    if snapshot is None:
                        snapshot = self.jobs.wpos()
                        if snapshot is None:
                            raise MachineFault("machine position is unknown")
                    elif not first_in_run:
                        self.jobs.go_to(snapshot)  # A9: back to the snapshot, wait for Idle
                    opts = JobOptions(origin_mode="current", wpos=snapshot)
                first_in_run = False
                self._emit("copy", batch, ji, ci)
                try:
                    run = self.jobs.start(
                        job.doc,
                        job.assets,
                        opts,
                        confirm_safety=self.confirm_safety,
                        cancelled=self.cancelled,
                    )
                    wait_job(run.handle, self.jobs.controller, cancelled=self.cancelled)
                except KerfError as exc:
                    failed[f"{ji}:{ci}"] = str(exc)
                    report.completed = sorted(done)
                    self._write_state(batch, done, failed)
                    raise
                burned_any = True
                done.add((ji, ci))
                failed.pop(f"{ji}:{ci}", None)
                report.executed += 1
                report.completed = sorted(done)
                self._write_state(batch, done, failed)
        return report
