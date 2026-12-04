"""Layer lookup/creation shared by the importers."""

from __future__ import annotations

from kerf.core.document import CutSettings, Document, Layer


class LayerPicker:
    """Reuse a document layer by colour (or image mode), else create a default one."""

    def __init__(self, doc: Document) -> None:
        self._layers = list(doc.layers)
        self.created: list[Layer] = []

    def _new_id(self) -> str:
        used = {layer.id for layer in self._layers}
        n = 1
        while f"L{n}" in used:
            n += 1
        return f"L{n}"

    def _make(self, name: str, color: str, mode: str) -> Layer:
        layer = Layer(
            id=self._new_id(),
            name=name,
            color=color,
            mode=mode,  # type: ignore[arg-type]
            settings=CutSettings(speed_mm_min=1000, power_max_pct=50),
        )
        self._layers.append(layer)
        self.created.append(layer)
        return layer

    def for_color(self, color: str) -> str:
        c = color.lower()
        for layer in self._layers:
            if layer.color.lower() == c and layer.mode != "image":
                return layer.id
        return self._make(c, c, "line").id

    def for_image(self) -> str:
        for layer in self._layers:
            if layer.mode == "image":
                return layer.id
        return self._make("image", "#888888", "image").id
