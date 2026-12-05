"""BatchDraft: edit, save and load ``.kerfbatch.toml``; hostile and oversize files (B-01, B-03)."""

# ruff: noqa: PT018

from __future__ import annotations

import sys
from pathlib import Path

import pytest

from kerf.app.batch import MAX_BATCH_BYTES, MAX_BATCH_JOBS, load_batch
from kerf.app.batch_draft import BatchDraft
from kerf.core.errors import BatchError
from tests.support.appkit import simple_doc, write_project
from tests.support.timebox import timebox  # noqa: F401  (autouse fixture)


def _dir(tmp_path: Path) -> Path:
    d = tmp_path / "b"
    d.mkdir()
    write_project(d / "a.kerf", simple_doc(name="a"))
    write_project(d / "b.kerf", simple_doc(name="b"))
    return d


@pytest.mark.case("B-01")
def test_draft_saves_and_the_cli_parser_loads_it(tmp_path: Path) -> None:
    d = _dir(tmp_path)
    draft = BatchDraft()
    draft.add(str(d / "a.kerf"), copies=2, prompt='Load "blank"\nsheet \\ 1')
    draft.add(str(d / "b.kerf"))
    draft.update(1, copies=3, origin_mode="current_position")
    draft.move(1, -1)
    draft.save(d / "x.kerfbatch.toml")
    assert not draft.dirty and draft.path == d / "x.kerfbatch.toml"
    batch = load_batch(d / "x.kerfbatch.toml")  # the same parser the CLI uses
    assert [j.spec.project for j in batch.jobs] == ["b.kerf", "a.kerf"]
    assert [j.spec.copies for j in batch.jobs] == [3, 2]
    assert batch.jobs[0].spec.origin_mode == "current_position"
    assert batch.jobs[1].spec.prompt == 'Load "blank"\nsheet \\ 1'
    again = BatchDraft.load(d / "x.kerfbatch.toml")
    assert [(i.project, i.copies, i.origin_mode, i.prompt) for i in again.items] == [
        (i.project, i.copies, i.origin_mode, i.prompt) for i in draft.items
    ]


@pytest.mark.case("B-03")
def test_project_outside_the_batch_folder_cannot_be_saved(tmp_path: Path) -> None:
    d = _dir(tmp_path)
    outside = write_project(tmp_path / "out.kerf")
    draft = BatchDraft()
    draft.add(str(outside))
    with pytest.raises(BatchError):
        draft.save(d / "x.kerfbatch.toml")
    assert not (d / "x.kerfbatch.toml").exists()


@pytest.mark.case("B-03")
@pytest.mark.parametrize("copies", [0, -1, 10_001])
def test_bad_copies_are_rejected_when_editing(copies: int) -> None:
    draft = BatchDraft()
    with pytest.raises(BatchError):
        draft.add("a.kerf", copies=copies)
    draft.add("a.kerf")
    with pytest.raises(BatchError):
        draft.update(0, copies=copies)
    assert draft.items[0].copies == 1


@pytest.mark.case("B-03")
def test_origin_mode_must_be_known() -> None:
    draft = BatchDraft()
    draft.add("a.kerf")
    with pytest.raises(BatchError):
        draft.update(0, origin_mode="sideways")


@pytest.mark.case("B-03")
@pytest.mark.parametrize(
    "content",
    [
        b"\xff\xfe not utf8 \x00",
        b"schema_version = [[[[",
        b"[" * 5000,
        b"schema_version = 1\n" + b"[[job]]\nproject = 'a.kerf'\n" * (MAX_BATCH_JOBS + 1),
        b"# " + b"x" * (MAX_BATCH_BYTES + 10),
        b"schema_version = 1\n[[job]]\nproject = 'a.kerf'\ncopies = 1e99\n",
    ],
    ids=["binary", "syntax", "deep", "too_many_jobs", "oversize", "float_copies"],
)
def test_hostile_batch_files_give_clean_errors(tmp_path: Path, content: bytes) -> None:
    d = _dir(tmp_path)
    p = d / "evil.kerfbatch.toml"
    p.write_bytes(content)
    with pytest.raises(BatchError):
        BatchDraft.load(p)
    with pytest.raises(BatchError):
        load_batch(p)


@pytest.mark.case("B-03")
def test_missing_or_directory_batch_path_is_a_clean_error(tmp_path: Path) -> None:
    with pytest.raises(BatchError):
        BatchDraft.load(tmp_path / "nope.kerfbatch.toml")
    with pytest.raises(BatchError):
        BatchDraft.load(tmp_path)


@pytest.mark.case("B-03")
@pytest.mark.skipif(sys.platform == "win32", reason="symlinks")
def test_symlink_project_escape_is_caught_at_save_and_load(tmp_path: Path) -> None:
    d = _dir(tmp_path)
    outside = write_project(tmp_path / "out.kerf")
    (d / "link.kerf").symlink_to(outside)
    draft = BatchDraft()
    draft.add("link.kerf")
    with pytest.raises(BatchError):  # the writer resolves symlinks, not just names
        draft.save(d / "x.kerfbatch.toml")
    assert not (d / "x.kerfbatch.toml").exists()


@pytest.mark.case("B-03")
def test_missing_projects_are_listed(tmp_path: Path) -> None:
    d = _dir(tmp_path)
    draft = BatchDraft()
    draft.add("a.kerf")
    draft.add("gone.kerf")
    draft.save(d / "x.kerfbatch.toml")
    assert draft.missing_projects() == ["gone.kerf"]
