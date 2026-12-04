"""Hostile import files (I-04): rejected or safely ignored, no network, fast."""

from __future__ import annotations

import time
from pathlib import Path

import pytest
from ezdxf.filemanagement import new as dxf_new

from kerf.core.assets import AssetStore
from kerf.core.errors import ImportFileError
from kerf.importers import ImportResult, import_file
from tests.support.projects import make_doc, png_header_only

NS = 'xmlns="http://www.w3.org/2000/svg" xmlns:xlink="http://www.w3.org/1999/xlink"'
OK_PATH = '<path d="M0 0 L10 10" stroke="#ff0000"/>'


def attempt(p: Path) -> ImportResult | None:
    """Import; either a clean ImportFileError or a normal result, within 2 s."""
    t0 = time.perf_counter()
    try:
        res: ImportResult | None = import_file(p, make_doc(), AssetStore())
    except ImportFileError:
        res = None
    assert time.perf_counter() - t0 < 2.0
    return res


def svg(tmp_path: Path, text: str, name: str = "h.svg") -> Path:
    p = tmp_path / name
    p.write_text(text, encoding="utf-8")
    return p


@pytest.mark.case("I-04")
def test_xxe_file_entity(tmp_path: Path) -> None:
    secret = tmp_path / "secret.txt"
    secret.write_text("TOPSECRET")
    doc = (
        f'<?xml version="1.0"?><!DOCTYPE svg [<!ENTITY x SYSTEM "file://{secret}">]>'
        f"<svg {NS}><text>&x;</text>{OK_PATH}</svg>"
    )
    with pytest.raises(ImportFileError, match="unsafe XML"):
        import_file(svg(tmp_path, doc), make_doc(), AssetStore())


@pytest.mark.case("I-04")
def test_xxe_http_entity(tmp_path: Path) -> None:
    doc = (
        '<!DOCTYPE svg [<!ENTITY x SYSTEM "http://evil.example/x">]>'
        f"<svg {NS}><text>&x;</text></svg>"
    )
    with pytest.raises(ImportFileError, match="unsafe XML"):
        import_file(svg(tmp_path, doc), make_doc(), AssetStore())


@pytest.mark.case("I-04")
def test_billion_laughs(tmp_path: Path) -> None:
    ents = '<!ENTITY a0 "lol">' + "".join(
        f'<!ENTITY a{i} "{f"&a{i - 1};" * 10}">' for i in range(1, 10)
    )
    doc = f"<!DOCTYPE svg [{ents}]><svg {NS}><text>&a9;</text></svg>"
    with pytest.raises(ImportFileError, match="unsafe XML"):
        import_file(svg(tmp_path, doc), make_doc(), AssetStore())


@pytest.mark.case("I-04")
@pytest.mark.parametrize(
    "href", ["http://evil.example/a.svg#x", "file:///etc/passwd", "other.svg#p", "//evil/x"]
)
def test_external_href_ignored(tmp_path: Path, href: str) -> None:
    body = f'<use xlink:href="{href}"/><use href="{href}"/>' + OK_PATH
    res = attempt(svg(tmp_path, f"<svg {NS}>{body}</svg>"))
    assert res is not None
    assert len(res.shapes) == 1
    assert any("external" in w for w in res.warnings)


@pytest.mark.case("I-04")
def test_external_image_href_ignored(tmp_path: Path) -> None:
    body = '<image xlink:href="http://evil.example/p.png" width="5" height="5"/>' + OK_PATH
    res = attempt(svg(tmp_path, f"<svg {NS}>{body}</svg>"))
    assert res is not None
    assert len(res.shapes) == 1


@pytest.mark.case("I-04")
def test_50mb_path_rejected(tmp_path: Path) -> None:
    p = tmp_path / "big.svg"
    with p.open("w") as f:
        f.write(f'<svg {NS}><path d="M0 0')
        chunk = " L1 1 L2 2 L3 3 L4 4" * 5000
        for _ in range(50 * 1024 * 1024 // len(chunk) + 1):
            f.write(chunk)
        f.write('"/></svg>')
    assert p.stat().st_size > 50 * 1024 * 1024
    assert attempt(p) is None


@pytest.mark.case("I-04")
def test_long_path_under_file_cap_rejected(tmp_path: Path) -> None:
    d = "M0 0" + " L1 1" * 600_000  # ~3 MB attribute
    assert attempt(svg(tmp_path, f'<svg {NS}><path d="{d}"/></svg>')) is None


@pytest.mark.case("I-04")
def test_too_many_elements(tmp_path: Path) -> None:
    body = "<g/>" * 200_000
    assert attempt(svg(tmp_path, f"<svg {NS}>{body}</svg>")) is None


@pytest.mark.case("I-04")
def test_use_expansion_bomb(tmp_path: Path) -> None:
    defs = '<path id="l0" d="M0 0 L1 1"/>'
    for i in range(1, 10):
        defs += f'<g id="l{i}">' + f'<use xlink:href="#l{i - 1}"/>' * 10 + "</g>"
    doc = f'<svg {NS}><defs>{defs}</defs><use xlink:href="#l9"/></svg>'
    assert attempt(svg(tmp_path, doc)) is None


@pytest.mark.case("I-04")
def test_use_cycle(tmp_path: Path) -> None:
    doc = f'<svg {NS}><g id="a"><use xlink:href="#a"/></g><use xlink:href="#a"/></svg>'
    assert attempt(svg(tmp_path, doc)) is None


@pytest.mark.case("I-04")
def test_deep_nesting(tmp_path: Path) -> None:
    doc = f"<svg {NS}>" + "<g>" * 5000 + OK_PATH + "</g>" * 5000 + "</svg>"
    assert attempt(svg(tmp_path, doc)) is None


@pytest.mark.case("I-04")
def test_png_decompression_bomb(tmp_path: Path) -> None:
    p = tmp_path / "bomb.png"
    p.write_bytes(png_header_only(20000, 10000))  # 200 MP declared
    assert attempt(p) is None
    with pytest.raises(ImportFileError, match="pixels"):  # rejected from the header
        import_file(p, make_doc(), AssetStore())


@pytest.mark.case("I-04")
def test_png_just_over_cap_and_truncated(tmp_path: Path) -> None:
    p = tmp_path / "cap.png"
    p.write_bytes(png_header_only(10001, 10000))
    assert attempt(p) is None
    t = tmp_path / "trunc.png"
    t.write_bytes(png_header_only(10, 10)[:30])
    assert attempt(t) is None


@pytest.mark.case("I-04")
def test_dxf_garbage_and_block_bomb(tmp_path: Path) -> None:
    g = tmp_path / "g.dxf"
    g.write_bytes(b"\x00\xff garbage \x00")
    assert attempt(g) is None
    d = dxf_new("R2010")
    d.blocks.new("B0").add_line((0, 0), (1, 1))
    for i in range(1, 8):
        blk = d.blocks.new(f"B{i}")
        for _ in range(12):
            blk.add_blockref(f"B{i - 1}", (0, 0))
    d.modelspace().add_blockref("B7", (0, 0))
    p = tmp_path / "bomb.dxf"
    d.saveas(p)
    assert attempt(p) is None
