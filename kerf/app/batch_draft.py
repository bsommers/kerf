"""Qt-free model behind the Batch window: an editable list of jobs that saves and loads
``.kerfbatch.toml`` through the same parser and writer as ``kerf batch``."""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path
from typing import Literal, cast

from kerf.app.batch import (
    MAX_BATCH_JOBS,
    BatchFile,
    JobSpec,
    read_batch_file,
    write_batch_file,
)
from kerf.core.errors import BatchError

OriginMode = Literal["absolute", "user_origin", "current_position"]
ORIGIN_MODES: tuple[str, ...] = ("absolute", "user_origin", "current_position")


@dataclass
class DraftItem:
    project: str  # relative to the batch file, or an absolute path until the batch is saved
    copies: int = 1
    origin_mode: str | None = None
    prompt: str | None = None


class BatchDraft:
    def __init__(self) -> None:
        self.items: list[DraftItem] = []
        self.machine: str | None = None
        self.port: str | None = None
        self.path: Path | None = None
        self.dirty = False

    # -- editing -----------------------------------------------------------------------
    def add(self, project: str, copies: int = 1, prompt: str | None = None) -> DraftItem:
        if len(self.items) >= MAX_BATCH_JOBS:
            raise BatchError(f"a batch holds at most {MAX_BATCH_JOBS} jobs")
        item = DraftItem(project, copies, None, prompt)
        self._validate(item)
        self.items.append(item)
        self.dirty = True
        return item

    def remove(self, index: int) -> None:
        del self.items[index]
        self.dirty = True

    def move(self, index: int, delta: int) -> int:
        j = index + delta
        if not (0 <= index < len(self.items) and 0 <= j < len(self.items)):
            return index
        self.items[index], self.items[j] = self.items[j], self.items[index]
        self.dirty = True
        return j

    def update(
        self,
        index: int,
        *,
        copies: int | None = None,
        origin_mode: str | None = None,
        prompt: str | None = None,
        clear_origin: bool = False,
        clear_prompt: bool = False,
    ) -> None:
        item = self.items[index]
        new = DraftItem(
            item.project,
            item.copies if copies is None else copies,
            None if clear_origin else (origin_mode or item.origin_mode),
            None if clear_prompt else (prompt if prompt is not None else item.prompt),
        )
        self._validate(new)
        self.items[index] = new
        self.dirty = True

    @staticmethod
    def _validate(item: DraftItem) -> None:
        try:
            JobSpec.model_validate(item.__dict__)
        except ValueError as exc:
            raise BatchError(f"invalid job: {str(exc).splitlines()[0]}") from exc

    # -- files -------------------------------------------------------------------------
    def _relative(self, batch_path: Path, project: str) -> str:
        p = Path(project)
        if not p.is_absolute():
            return project
        try:
            rel = os.path.relpath(p, batch_path.parent.resolve())
        except ValueError as exc:  # different drive on Windows
            raise BatchError(f"{p.name} is on another drive than the batch file") from exc
        if rel.startswith("..") or Path(rel).is_absolute():
            raise BatchError(f"{p.name} must sit in or below the batch file's folder")
        return Path(rel).as_posix()

    def to_file(self, batch_path: Path) -> BatchFile:
        try:
            return BatchFile(
                schema_version=1,
                machine=self.machine,
                port=self.port,
                job=[
                    JobSpec(
                        project=self._relative(batch_path, i.project),
                        copies=i.copies,
                        origin_mode=cast(OriginMode | None, i.origin_mode),
                        prompt=i.prompt,
                    )
                    for i in self.items
                ],
            )
        except ValueError as exc:
            if isinstance(exc, BatchError):
                raise
            raise BatchError(f"cannot save: {str(exc).splitlines()[0]}") from exc

    def save(self, batch_path: Path) -> None:
        batch_path = Path(batch_path)
        parsed = self.to_file(batch_path)
        write_batch_file(batch_path, parsed)
        self.items = [DraftItem(j.project, j.copies, j.origin_mode, j.prompt) for j in parsed.job]
        self.path = batch_path
        self.dirty = False

    @classmethod
    def load(cls, batch_path: Path) -> BatchDraft:
        parsed, _raw = read_batch_file(Path(batch_path))
        d = cls()
        d.items = [DraftItem(j.project, j.copies, j.origin_mode, j.prompt) for j in parsed.job]
        d.machine, d.port = parsed.machine, parsed.port
        d.path = Path(batch_path)
        return d

    def missing_projects(self) -> list[str]:
        """Projects that do not exist (relative ones are resolved against the batch file)."""
        base = self.path.parent if self.path else Path.cwd()
        return [i.project for i in self.items if not (base / i.project).is_file()]
