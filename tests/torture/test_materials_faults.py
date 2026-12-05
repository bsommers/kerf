"""Material DB faults surface as MaterialDBError and never hang (M-08)."""

from __future__ import annotations

import os
import sqlite3
import sys
import time
from pathlib import Path

import pytest

from kerf.materials.db import MaterialDB, MaterialDBError


@pytest.mark.case("M-08")
def test_corrupt_file(tmp_path: Path) -> None:
    p = tmp_path / "bad.sqlite"
    p.write_bytes(b"this is definitely not a sqlite database" * 50)
    t = time.monotonic()
    with pytest.raises(MaterialDBError):
        MaterialDB(p)
    assert time.monotonic() - t < 2


@pytest.mark.case("M-08")
def test_locked_by_other_connection(tmp_path: Path) -> None:
    p = tmp_path / "locked.sqlite"
    c = sqlite3.connect(p, isolation_level=None)
    c.execute("CREATE TABLE t(x)")
    c.execute("BEGIN EXCLUSIVE")
    t = time.monotonic()
    try:
        with pytest.raises(MaterialDBError):
            MaterialDB(p)
    finally:
        c.execute("ROLLBACK")
        c.close()
    assert time.monotonic() - t < 2


@pytest.mark.case("M-08")
@pytest.mark.skipif(
    sys.platform == "win32", reason="chmod does not make a directory read-only on Windows"
)
@pytest.mark.skipif(
    getattr(os, "geteuid", lambda: 1)() == 0, reason="root ignores directory permissions"
)
def test_read_only_directory(tmp_path: Path) -> None:
    d = tmp_path / "ro"
    d.mkdir()
    d.chmod(0o555)
    try:
        with pytest.raises(MaterialDBError):
            MaterialDB(d / "m.sqlite")
    finally:
        d.chmod(0o755)
