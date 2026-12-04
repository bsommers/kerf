"""Faults during save leave the original intact (D-06).

Contract: failures surface as ``ProjectSaveError`` (a KerfError); the old file is
byte-identical and no temp files remain.
"""

from __future__ import annotations

import errno
import os
from pathlib import Path

import pytest

from kerf.core.assets import AssetStore
from kerf.core.errors import KerfError, ProjectSaveError
from kerf.core.project import load_project, save_project
from tests.support.projects import make_doc


def _boom(*_a: object, **_k: object) -> None:
    raise OSError(errno.ENOSPC, "No space left on device")


@pytest.mark.case("D-06")
@pytest.mark.parametrize("target", ["replace", "write", "fsync"])
def test_fault_keeps_original(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, target: str) -> None:
    p = tmp_path / "doc.kerf"
    save_project(make_doc(), AssetStore(), p)
    original = p.read_bytes()
    changed = make_doc().model_copy(update={"name": "changed"})
    with monkeypatch.context() as m:
        m.setattr(os, target, _boom)
        with pytest.raises(ProjectSaveError) as ei:
            save_project(changed, AssetStore(), p)
    assert isinstance(ei.value, KerfError)
    assert p.read_bytes() == original
    assert [x.name for x in tmp_path.iterdir()] == ["doc.kerf"]
    assert load_project(p)[0].name == "demo"


@pytest.mark.case("D-06")
def test_permission_denied_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import tempfile

    p = tmp_path / "doc.kerf"
    with monkeypatch.context() as m:
        m.setattr(
            tempfile,
            "mkstemp",
            lambda *a, **k: (_ for _ in ()).throw(PermissionError(13, "denied")),
        )
        with pytest.raises(ProjectSaveError):
            save_project(make_doc(), AssetStore(), p)
    assert list(tmp_path.iterdir()) == []


@pytest.mark.case("D-06")
def test_missing_asset_typed_error(tmp_path: Path) -> None:
    with pytest.raises(ProjectSaveError):
        save_project(make_doc("d" * 64), AssetStore(), tmp_path / "x.kerf")
    assert list(tmp_path.iterdir()) == []
