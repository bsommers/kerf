"""DocumentService: Qt-free document edits that can be inverted exactly."""

from __future__ import annotations

import pytest

from kerf.app.services import DocumentService
from kerf.core.document import Document, EllipseShape, RectShape
from tests.support.appkit import simple_doc
from tests.support.projects import uid


def _rect(n: int, layer: str = "L1") -> RectShape:
    return RectShape(id=uid(n), layer_id=layer, w=5, h=5)


def test_add_remove_update_return_previous_document() -> None:
    svc = DocumentService(simple_doc())
    base = svc.document
    assert svc.add_shapes([_rect(2), _rect(3)]) == base
    assert [s.id for s in svc.document.shapes] == [uid(1), uid(2), uid(3)]
    after_add = svc.document
    moved = _rect(2).model_copy(update={"transform": (1, 0, 0, 1, 9, 9)})
    assert svc.update_shape(moved) == after_add
    assert svc.document.shapes[1] == moved
    assert svc.remove_shapes([uid(1)]) is not None
    assert [s.id for s in svc.document.shapes] == [uid(2), uid(3)]


def test_replace_restores_exactly() -> None:
    svc = DocumentService(simple_doc())
    base = svc.document
    prev = svc.add_shapes([_rect(2)])
    changed = svc.document
    svc.replace(prev)
    assert svc.document == base
    svc.replace(changed)
    assert svc.document != base


def test_subscribers_see_old_and_new_and_can_unsubscribe() -> None:
    svc = DocumentService(simple_doc())
    seen: list[tuple[Document, Document]] = []
    off = svc.subscribe(lambda old, new: seen.append((old, new)))
    base = svc.document
    svc.add_shapes([_rect(2)])
    assert seen[0][0] == base
    assert len(seen[0][1].shapes) == 2
    off()
    svc.add_shapes([_rect(3)])
    assert len(seen) == 1


def test_set_layers_and_validation() -> None:
    svc = DocumentService(simple_doc())
    layer = svc.document.layers[0]
    svc.set_layers([layer.model_copy(update={"color": "#00ff00"})])
    assert svc.document.layers[0].color == "#00ff00"
    with pytest.raises(ValueError, match="unknown layer"):
        svc.set_layers([layer.model_copy(update={"id": "other"})])
    with pytest.raises(ValueError, match="unknown layer"):
        svc.add_shapes([_rect(5, "nope")])
    with pytest.raises(ValueError, match="duplicate shape id"):
        svc.add_shapes([_rect(1)])
    with pytest.raises(KeyError):
        svc.remove_shapes([uid(77)])
    with pytest.raises(KeyError):
        svc.update_shape(EllipseShape(id=uid(77), layer_id="L1", rx=1, ry=1))
    assert len(svc.document.shapes) == 1
