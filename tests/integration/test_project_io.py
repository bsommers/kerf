"""Project save/load round trips (D-01, D-02)."""

from __future__ import annotations

import io
import zipfile
from pathlib import Path

import numpy as np
import pytest
from PIL import Image

from kerf.core.assets import AssetStore
from kerf.core.project import load_project, save_project
from tests.support.projects import make_doc, png_bytes


@pytest.mark.case("D-01")
def test_round_trip_all_kinds_and_asset(tmp_path: Path) -> None:
    store = AssetStore()
    data = png_bytes()
    sha = store.put(data)
    doc = make_doc(sha)
    assert {s.kind for s in doc.shapes} == {"rect", "ellipse", "polygon", "path", "text", "image"}
    p = tmp_path / "a.kerf"
    save_project(doc, store, p)
    doc2, store2 = load_project(p)
    assert doc2 == doc
    assert store2.bytes(sha) == data
    assert store2.ids() == [sha]
    assert sha in store2


@pytest.mark.case("D-01")
def test_read_gray_and_alpha_over_white() -> None:
    store = AssetStore()
    gray = store.read(store.put(png_bytes((4, 3), "L", 100)))
    assert gray.dtype == np.uint8
    assert gray.shape == (3, 4)
    assert (gray == 100).all()
    buf = io.BytesIO()
    im = Image.new("RGBA", (2, 1), (0, 0, 0, 0))
    im.putpixel((1, 0), (0, 0, 0, 255))
    im.save(buf, "PNG")
    arr = store.read(store.put(buf.getvalue()))
    assert arr[0, 0] == 255
    assert arr[0, 1] == 0
    jb = io.BytesIO()
    Image.new("RGB", (3, 3), (255, 255, 255)).save(jb, "JPEG")
    sha = store.put(jb.getvalue())
    assert store.read(sha).shape == (3, 3)


@pytest.mark.case("D-01")
def test_jpeg_member_extension(tmp_path: Path) -> None:
    store = AssetStore()
    jb = io.BytesIO()
    Image.new("RGB", (3, 3), (10, 20, 30)).save(jb, "JPEG")
    sha = store.put(jb.getvalue())
    p = tmp_path / "j.kerf"
    save_project(make_doc(sha), store, p)
    with zipfile.ZipFile(p) as zf:
        assert f"assets/{sha}.jpg" in zf.namelist()
    assert load_project(p)[1].bytes(sha) == jb.getvalue()


@pytest.mark.case("D-02")
def test_double_save_identical(tmp_path: Path) -> None:
    store = AssetStore()
    sha = store.put(png_bytes())
    doc = make_doc(sha)
    a, b = tmp_path / "a.kerf", tmp_path / "b.kerf"
    save_project(doc, store, a)
    save_project(doc, store, b)
    save_project(doc, store, a)
    assert a.read_bytes() == b.read_bytes()
    with zipfile.ZipFile(a) as zf:
        names = zf.namelist()
        assert names == sorted(names)
        assert all(i.date_time == (1980, 1, 1, 0, 0, 0) for i in zf.infolist())
    assert sorted(p.name for p in tmp_path.iterdir()) == ["a.kerf", "b.kerf"]
