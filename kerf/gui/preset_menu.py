"""Layer presets: apply a saved preset to a layer, or save a layer's settings as one.

``PresetActions`` is the logic (config store + the Layers panel's current layer, edits through
``DocumentEditor``); ``PresetMenu`` is the menu that lists it. The registry command
``presets`` supplies the menu title; the CLI shares the same store.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import TYPE_CHECKING

from PySide6.QtGui import QAction
from PySide6.QtWidgets import QInputDialog, QMenu, QWidget

from kerf.app import edit_ops as ops
from kerf.app.commands import REGISTRY
from kerf.core.config import ConfigStore
from kerf.core.errors import KerfError

if TYPE_CHECKING:
    from kerf.gui.layers_panel import LayersPanel


class PresetActions:
    def __init__(self, config: ConfigStore, panel: LayersPanel) -> None:
        self.config = config
        self.panel = panel

    def names(self) -> list[str]:
        """Names of the saved presets that fit the current layer's mode."""
        layer = self.panel.current_layer()
        if layer is None:
            return []
        return sorted(p.name for p in self.config.load_presets().presets if p.mode == layer.mode)

    def apply(self, name: str) -> None:
        layer = self.panel.current_layer()
        if layer is None:
            raise KerfError("no layer selected")
        for p in self.config.load_presets().presets:
            if p.name == name and p.mode == layer.mode:
                self.panel.replace_current(ops.with_preset(layer, p), f"Apply preset {name}")
                return
        raise KerfError(f"no preset {name!r} for mode {layer.mode!r}")

    def save(self, name: str) -> None:
        """Save the current layer's settings as preset ``name`` (replacing one of that name)."""
        layer = self.panel.current_layer()
        if layer is None:
            raise KerfError("no layer selected")
        name = name.strip()
        if not name:
            raise KerfError("preset name is empty")
        if name in self.names():
            self.config.delete_preset(name, layer.mode)
        self.config.add_preset(ops.layer_as_preset(layer, name))


class PresetMenu(QMenu):
    """Apply preset ▸ names, Save as preset, Material recipe."""

    def __init__(
        self,
        actions: PresetActions,
        open_materials: Callable[[], None],
        parent: QWidget | None = None,
        ask_name: Callable[[], str | None] | None = None,
        guard: Callable[[Callable[[], None]], None] | None = None,
    ) -> None:
        super().__init__(REGISTRY["presets"].title, parent)
        self.setObjectName("menu_presets")
        self.actions_ = actions
        self._open_materials = open_materials
        self._ask_name = ask_name or self._dialog_name
        self._guard = guard or (lambda fn: fn())
        self.apply_menu = QMenu("Apply preset", self)
        self.apply_menu.setObjectName("menu_apply_preset")
        self.aboutToShow.connect(self.rebuild)
        self.rebuild()

    def _dialog_name(self) -> str | None:
        name, ok = QInputDialog.getText(self, "Save preset", "Preset name:")
        return name if ok else None

    def rebuild(self) -> None:
        self.clear()
        names = self.actions_.names()
        sub = self.apply_menu
        sub.clear()
        self.addMenu(sub)
        sub.setEnabled(bool(names))
        for name in names:
            act = sub.addAction(name)
            assert act is not None
            act.triggered.connect(
                lambda _c=False, n=name: self._guard(lambda: self.actions_.apply(n))
            )
        self.addSeparator()
        save = QAction("Save layer as preset...", self)
        save.setObjectName("action_save_preset")
        save.triggered.connect(lambda _c=False: self._guard(self.save_as))
        self.addAction(save)
        mat = QAction(REGISTRY["materials"].title + "...", self)
        mat.setObjectName("action_layer_material")
        mat.triggered.connect(lambda _c=False: self._guard(self._open_materials))
        self.addAction(mat)

    def save_as(self) -> None:
        name = self._ask_name()
        if name:
            self.actions_.save(name)
