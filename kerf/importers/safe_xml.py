"""Hardened XML parsing for untrusted SVG: no DTDs, entities or external references."""

from __future__ import annotations

import xml.etree.ElementTree as ET
from typing import Final

from defusedxml import DefusedXmlException  # type: ignore[import-untyped]
from defusedxml.ElementTree import fromstring  # type: ignore[import-untyped]

from kerf.core.errors import ImportFileError

MAX_FILE_BYTES: Final = 8 * 1024 * 1024
MAX_ELEMENTS: Final = 50_000
MAX_DEPTH: Final = 64
MAX_EXPANDED_ELEMENTS: Final = 200_000  # after <use> expansion
MAX_ATTR_CHARS: Final = 2 * 1024 * 1024


def _local(tag: str) -> str:
    return tag.rsplit("}", 1)[-1] if isinstance(tag, str) else ""


def parse_svg_xml(data: bytes, name: str) -> ET.Element:
    """Parse ``data`` safely; raise ImportFileError on DTDs, entities or oversize content."""
    if len(data) > MAX_FILE_BYTES:
        raise ImportFileError(f"file is larger than {MAX_FILE_BYTES // (1024 * 1024)} MiB", name)
    try:
        root: ET.Element = fromstring(
            data, forbid_dtd=True, forbid_entities=True, forbid_external=True
        )
    except DefusedXmlException as exc:
        raise ImportFileError(f"unsafe XML rejected ({type(exc).__name__})", name) from exc
    except (ET.ParseError, ValueError) as exc:
        raise ImportFileError(f"not valid XML: {exc}", name) from exc
    if _local(root.tag) != "svg":
        raise ImportFileError("root element is not <svg>", name)
    return root


def check_limits(root: ET.Element, name: str) -> None:
    """Enforce element count, nesting depth, attribute size and <use> expansion limits."""
    count = 0
    by_id: dict[str, ET.Element] = {}
    stack: list[tuple[ET.Element, int]] = [(root, 1)]
    while stack:
        el, depth = stack.pop()
        count += 1
        if count > MAX_ELEMENTS:
            raise ImportFileError(f"more than {MAX_ELEMENTS} elements", name)
        if depth > MAX_DEPTH:
            raise ImportFileError(f"nesting deeper than {MAX_DEPTH}", name)
        for v in el.attrib.values():
            if len(v) > MAX_ATTR_CHARS:
                raise ImportFileError("attribute value too large (path data?)", name)
        eid = el.get("id")
        if eid is not None:
            by_id.setdefault(eid, el)
        stack.extend((c, depth + 1) for c in el)

    memo: dict[int, int] = {}
    active: set[int] = set()

    def size(el: ET.Element) -> int:
        key = id(el)
        if key in memo:
            return memo[key]
        if key in active:
            raise ImportFileError("<use> reference cycle", name)
        active.add(key)
        total = 1 + sum(size(c) for c in el)
        if _local(el.tag) == "use":
            ref = el.get("{http://www.w3.org/1999/xlink}href") or el.get("href") or ""
            target = by_id.get(ref[1:]) if ref.startswith("#") else None
            if target is not None:
                total += size(target)
        if total > MAX_EXPANDED_ELEMENTS:
            raise ImportFileError("<use> expansion too large", name)
        active.discard(key)
        memo[key] = total
        return total

    try:
        size(root)
    except RecursionError as exc:
        raise ImportFileError("document too deeply nested", name) from exc
