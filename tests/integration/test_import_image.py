"""Image import (I-03)."""

from __future__ import annotations

import io
from pathlib import Path

import pytest
from PIL import Image

from kerf.core.assets import AssetStore
from kerf.core.document import ImageShape
from kerf.core.errors import ImportFileError
from kerf.importers import ImportResult, import_file
from tests.support.projects import make_doc


def save(tmp_path: Path, im: Image.Image, name: str, **kw: object) -> Path:
    p = tmp_path / name
    im.save(p, **kw)  # type: ignore[arg-type]
    return p


def run(p: Path, assets: AssetStore | None = None) -> ImportResult:
    return import_file(p, make_doc(), assets if assets is not None else AssetStore())


def only_image(res: ImportResult) -> ImageShape:
    assert len(res.shapes) == 1
    s = res.shapes[0]
    assert isinstance(s, ImageShape)
    return s


@pytest.mark.case("I-03")
@pytest.mark.parametrize("ext", ["png", "jpg", "jpeg", "bmp"])
def test_formats_grayscale_and_dpi(tmp_path: Path, ext: str) -> None:
    im = Image.new("RGB", (100, 50), (200, 200, 200))
    p = save(tmp_path, im, f"a.{ext}", dpi=(254, 254))
    assets = AssetStore()
    res = run(p, assets)
    s = only_image(res)
    assert (s.w_mm, s.h_mm) == pytest.approx((10.0, 5.0), abs=0.01)
    assert not any("dpi" in w.lower() for w in res.warnings)
    arr = assets.read(s.asset)
    assert arr.shape == (50, 100)
    assert abs(int(arr[0, 0]) - 200) <= 2
    assert len(res.layers_created) == 1
    assert res.layers_created[0].mode == "image"
    assert s.layer_id == res.layers_created[0].id


@pytest.mark.case("I-03")
def test_default_dpi_warns(tmp_path: Path) -> None:
    p = save(tmp_path, Image.new("L", (96, 48), 10), "a.png")
    res = run(p)
    s = only_image(res)
    assert (s.w_mm, s.h_mm) == pytest.approx((25.4, 12.7), abs=0.01)
    assert any("96" in w for w in res.warnings)


@pytest.mark.case("I-03")
def test_alpha_composited_on_white(tmp_path: Path) -> None:
    im = Image.new("RGBA", (4, 4), (0, 0, 0, 0))
    im.putpixel((0, 0), (0, 0, 0, 255))
    assets = AssetStore()
    arr = assets.read(only_image(run(save(tmp_path, im, "a.png"), assets)).asset)
    assert arr[0, 0] == 0
    assert arr[3, 3] == 255


@pytest.mark.case("I-03")
def test_exif_rotation_honoured(tmp_path: Path) -> None:
    im = Image.new("L", (40, 20), 100)
    exif = Image.Exif()
    exif[0x0112] = 6  # rotate 90 CW to display
    p = save(tmp_path, im, "a.jpg", exif=exif, dpi=(254, 254))
    assets = AssetStore()
    s = only_image(run(p, assets))
    assert (s.w_mm, s.h_mm) == pytest.approx((2.0, 4.0), abs=0.01)
    assert assets.read(s.asset).shape == (40, 20)


@pytest.mark.case("I-03")
def test_reuses_image_layer_and_rejects_garbage(tmp_path: Path) -> None:
    p = save(tmp_path, Image.new("L", (4, 4), 0), "a.png")
    doc = make_doc()
    first = import_file(p, doc, AssetStore())
    doc.layers.extend(first.layers_created)
    second = import_file(p, doc, AssetStore())
    assert second.layers_created == []
    assert second.shapes[0].layer_id == first.layers_created[0].id
    bad = tmp_path / "bad.png"
    bad.write_bytes(b"not a png")
    with pytest.raises(ImportFileError):
        run(bad)
    buf = io.BytesIO()
    Image.new("L", (2, 2)).save(buf, "PNG")
