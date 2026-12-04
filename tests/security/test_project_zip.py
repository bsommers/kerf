"""Hostile project archives (D-05)."""

from __future__ import annotations

import hashlib
import stat
import time
import zipfile
from pathlib import Path

import pytest

from kerf.core.assets import AssetStore
from kerf.core.errors import ProjectLoadError
from kerf.core.project import load_project, save_project
from tests.support.projects import make_doc, png_bytes, png_header_only

GOOD_JSON = make_doc().model_dump_json().encode()


def build(path: Path, members: list[tuple[str | zipfile.ZipInfo, bytes]]) -> Path:
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as zf:
        for name, data in members:
            zf.writestr(name, data)
    return path


def assert_rejected(path: Path, tmp_path: Path, match: str | None = None) -> None:
    before = sorted(p.name for p in tmp_path.rglob("*"))
    t0 = time.perf_counter()
    with pytest.raises(ProjectLoadError, match=match):
        load_project(path)
    assert time.perf_counter() - t0 < 1.0
    assert sorted(p.name for p in tmp_path.rglob("*")) == before


@pytest.mark.case("D-05")
def test_baseline_good(tmp_path: Path) -> None:
    load_project(build(tmp_path / "ok.kerf", [("project.json", GOOD_JSON)]))


@pytest.mark.case("D-05")
@pytest.mark.parametrize(
    "name",
    [
        "../evil",
        "../project.json",
        "/abs/project.json",
        "/project.json",
        "assets\\x.png",
        "assets/../project.json",
        "extra.txt",
        "assets/",
        "assets/abc.png",
        "project.json\n",
        "assets/" + "A" * 64 + ".png",
    ],
)
def test_bad_names(tmp_path: Path, name: str) -> None:
    assert_rejected(
        build(tmp_path / "h.kerf", [("project.json", GOOD_JSON), (name, b"x")]), tmp_path
    )


@pytest.mark.case("D-05")
def test_symlink_entry(tmp_path: Path) -> None:
    zi = zipfile.ZipInfo("assets/" + "a" * 64 + ".png")
    zi.create_system = 3
    zi.external_attr = (stat.S_IFLNK | 0o777) << 16
    assert_rejected(
        build(tmp_path / "h.kerf", [("project.json", GOOD_JSON), (zi, png_bytes())]),
        tmp_path,
        match="non-regular",
    )


@pytest.mark.case("D-05")
def test_duplicate_members(tmp_path: Path) -> None:
    p = tmp_path / "h.kerf"
    with pytest.warns(UserWarning, match="Duplicate name"):
        build(p, [("project.json", GOOD_JSON), ("project.json", GOOD_JSON)])
    assert_rejected(p, tmp_path)


@pytest.mark.case("D-05")
def test_missing_project_json_and_not_zip(tmp_path: Path) -> None:
    assert_rejected(build(tmp_path / "h.kerf", [("assets/" + "a" * 64 + ".png", b"x")]), tmp_path)
    junk = tmp_path / "junk.kerf"
    junk.write_bytes(b"not a zip" * 100)
    assert_rejected(junk, tmp_path)


@pytest.mark.case("D-05")
def test_stream_bomb_project_json(tmp_path: Path) -> None:
    p = build(tmp_path / "h.kerf", [("project.json", b"0" * (65 * 1024 * 1024))])
    assert p.stat().st_size < 1_000_000
    t0 = time.perf_counter()
    with pytest.raises(ProjectLoadError):
        load_project(p)
    assert time.perf_counter() - t0 < 1.0


@pytest.mark.case("D-05")
def test_declared_size_2gb(tmp_path: Path) -> None:
    p = build(tmp_path / "h.kerf", [("project.json", GOOD_JSON)])
    raw = bytearray(p.read_bytes())
    cd = raw.rfind(b"PK\x01\x02")
    raw[cd + 24 : cd + 28] = (2 * 1024**3).to_bytes(4, "little")
    p.write_bytes(bytes(raw))
    assert_rejected(p, tmp_path)


@pytest.mark.case("D-05")
def test_many_members(tmp_path: Path) -> None:
    p = tmp_path / "h.kerf"
    with zipfile.ZipFile(p, "w", zipfile.ZIP_STORED) as zf:
        zf.writestr("project.json", GOOD_JSON)
        for i in range(100_000):
            zf.writestr(f"x/{i}", b"")
    assert_rejected(p, tmp_path)


@pytest.mark.case("D-05")
def test_hash_mismatch(tmp_path: Path) -> None:
    store = AssetStore()
    sha = store.put(png_bytes())
    other = png_bytes((5, 5))
    assert hashlib.sha256(other).hexdigest() != sha
    doc = make_doc(sha)
    p = build(
        tmp_path / "h.kerf",
        [("project.json", doc.model_dump_json().encode()), (f"assets/{sha}.png", other)],
    )
    assert_rejected(p, tmp_path, match="sha256")


@pytest.mark.case("D-05")
def test_missing_referenced_asset(tmp_path: Path) -> None:
    doc = make_doc("c" * 64)
    assert_rejected(
        build(tmp_path / "h.kerf", [("project.json", doc.model_dump_json().encode())]), tmp_path
    )


@pytest.mark.case("D-05")
def test_image_over_100mp(tmp_path: Path) -> None:
    big = png_header_only(20_000, 20_000)
    sha = hashlib.sha256(big).hexdigest()
    doc = make_doc(sha)
    p = build(
        tmp_path / "h.kerf",
        [("project.json", doc.model_dump_json().encode()), (f"assets/{sha}.png", big)],
    )
    assert_rejected(p, tmp_path)
    with pytest.raises(Exception, match="pixels"):
        AssetStore().put(big)


@pytest.mark.case("D-05")
def test_asset_store_rejects_non_images() -> None:
    with pytest.raises(Exception, match="unsupported"):
        AssetStore().put(b"GIF89a....")


@pytest.mark.case("D-05")
def test_saved_file_still_loads(tmp_path: Path) -> None:
    p = tmp_path / "s.kerf"
    save_project(make_doc(), AssetStore(), p)
    load_project(p)
