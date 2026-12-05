"""D-07: autosave writes to the data dir; recovery is offered when the autosave is newer."""

# ruff: noqa: PT018

from __future__ import annotations

import os
from pathlib import Path

import pytest

from kerf.app.autosave import AutosaveStore
from kerf.core.assets import AssetStore
from kerf.core.errors import KerfError
from kerf.core.project import load_project
from tests.support.appkit import simple_doc, write_project
from tests.support.timebox import timebox  # noqa: F401  (autouse fixture)


@pytest.mark.case("D-07")
def test_autosave_lands_in_the_data_dir_and_round_trips(tmp_path: Path) -> None:
    store = AutosaveStore(tmp_path / "data")
    src = write_project(tmp_path / "p.kerf", simple_doc(name="saved"))
    doc = simple_doc(x=77.0, name="edited")
    out = store.write(doc, AssetStore(), src)
    assert out.parent == tmp_path / "data" / "autosave"
    assert load_project(out)[0] == doc
    assert not list(out.parent.glob(".*.tmp"))
    assert load_project(src)[0].name == "saved"  # the project file itself is untouched


@pytest.mark.case("D-07")
def test_recovery_offered_only_when_autosave_is_newer(tmp_path: Path) -> None:
    store = AutosaveStore(tmp_path / "data")
    src = write_project(tmp_path / "p.kerf")
    out = store.write(simple_doc(name="edited"), AssetStore(), src)
    os.utime(src, (1_000_000, 1_000_000))
    os.utime(out, (2_000_000, 2_000_000))
    offers = store.pending()
    assert len(offers) == 1
    o = offers[0]
    assert (o.source, o.name, o.written_at, o.source_mtime) == (
        src.resolve(),
        "edited",
        2_000_000,
        1_000_000,
    )
    assert store.load(o)[0].name == "edited"
    os.utime(src, (3_000_000, 3_000_000))  # saved after the autosave: nothing to recover
    assert store.pending() == []


@pytest.mark.case("D-07")
def test_untitled_and_vanished_sources_are_offered(tmp_path: Path) -> None:
    store = AutosaveStore(tmp_path / "data")
    store.write(simple_doc(name="scratch"), AssetStore(), None)
    gone = tmp_path / "gone.kerf"
    store.write(simple_doc(name="orphan"), AssetStore(), gone)
    names = {o.name: o.source for o in store.pending()}
    assert names == {"scratch": None, "orphan": gone.resolve()}


@pytest.mark.case("D-07")
def test_discard_removes_the_slot(tmp_path: Path) -> None:
    store = AutosaveStore(tmp_path / "data")
    store.write(simple_doc(), AssetStore(), None)
    store.discard(None)
    assert store.pending() == [] and not list((tmp_path / "data" / "autosave").iterdir())
    store.discard(None)  # idempotent


@pytest.mark.case("D-07")
def test_corrupt_or_hostile_autosave_files_are_skipped_or_error_cleanly(tmp_path: Path) -> None:
    store = AutosaveStore(tmp_path / "data")
    d = tmp_path / "data" / "autosave"
    d.mkdir(parents=True)
    (d / "a.json").write_text("{not json")
    (d / "a.kerf").write_bytes(b"junk")
    (d / "b.json").write_text('{"schema_version": 1, "source": 5, "name": "x"}')
    (d / "b.kerf").write_bytes(b"junk")
    (d / "c.json").write_text("x" * 100_000)
    (d / "c.kerf").write_bytes(b"junk")
    (d / "d.json").write_text('{"schema_version": 1, "source": null, "name": "d"}')
    (d / "d.kerf").write_bytes(b"junk")
    offers = store.pending()
    assert [o.key for o in offers] == ["d"]
    with pytest.raises(KerfError):  # unreadable project: a typed error, not a crash
        store.load(offers[0])


@pytest.mark.case("D-07")
def test_write_failure_keeps_the_previous_autosave(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    store = AutosaveStore(tmp_path / "data")
    out = store.write(simple_doc(name="first"), AssetStore(), None)

    def boom(*_a: object, **_k: object) -> None:
        raise OSError("disk full")

    monkeypatch.setattr("kerf.core.atomic.os.replace", boom)
    with pytest.raises(KerfError):
        store.write(simple_doc(name="second"), AssetStore(), None)
    monkeypatch.undo()
    assert load_project(out)[0].name == "first"
