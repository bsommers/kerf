"""Material picker: choose a material and recipe for the current layer, or save the layer as one.

Recipes are per laser profile (the active machine), as in the CLI. Applying a recipe copies its
settings onto the layer and links ``material_recipe_id``; the edit is one undo step.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QDialog,
    QDialogButtonBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from kerf.app import edit_ops as ops
from kerf.core.document import Layer
from kerf.core.errors import KerfError
from kerf.materials.db import MaterialDB, MaterialRow, RecipeRow

if TYPE_CHECKING:
    from kerf.gui.main_window import MainWindow


class MaterialDialog(QDialog):
    def __init__(
        self,
        db: MaterialDB,
        laser_profile: str,
        layer: Layer | None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.setWindowTitle("Material library")
        self.db = db
        self.laser_profile = laser_profile
        self.layer = layer
        self._materials: list[MaterialRow] = []
        self._recipes: list[RecipeRow] = []
        self.saved_recipe_id: int | None = None

        self.search_edit = QLineEdit()
        self.search_edit.setPlaceholderText("Search materials")
        self.material_list = QListWidget()
        self.material_list.setObjectName("material_list")
        self.recipe_list = QListWidget()
        self.recipe_list.setObjectName("recipe_list")
        self.status = QLabel("")
        self.apply_btn = QPushButton("Apply to layer")
        self.save_btn = QPushButton("Save layer as recipe")
        self.apply_btn.setEnabled(False)
        self.save_btn.setEnabled(False)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Close)
        buttons.rejected.connect(self.reject)
        row = QHBoxLayout()
        row.addWidget(self.apply_btn)
        row.addWidget(self.save_btn)
        lay = QVBoxLayout(self)
        lay.addWidget(self.search_edit)
        lay.addWidget(self.material_list)
        lay.addWidget(QLabel(f"Recipes for {laser_profile}"))
        lay.addWidget(self.recipe_list)
        lay.addWidget(self.status)
        lay.addLayout(row)
        lay.addWidget(buttons)

        self.search_edit.textChanged.connect(self.search)
        self.material_list.currentRowChanged.connect(self._on_material)
        self.recipe_list.currentRowChanged.connect(self._on_recipe)
        self.apply_btn.clicked.connect(self.accept)
        self.save_btn.clicked.connect(self._save_clicked)
        self.search("")

    # ------------------------------------------------------------------ queries
    def search(self, text: str) -> None:
        self._materials = self.db.search(text)
        self.material_list.clear()
        for m in self._materials:
            item = QListWidgetItem(f"{m.name}  ({m.category}, {m.thickness_mm:g} mm)")
            item.setData(Qt.ItemDataRole.UserRole, m.id)
            self.material_list.addItem(item)
        self._show_recipes(None)

    def select_material(self, material_id: int) -> None:
        for i, m in enumerate(self._materials):
            if m.id == material_id:
                self.material_list.setCurrentRow(i)
                return
        raise KerfError(f"no material with id {material_id}")

    def selected_material(self) -> MaterialRow | None:
        i = self.material_list.currentRow()
        return self._materials[i] if 0 <= i < len(self._materials) else None

    def selected_recipe(self) -> RecipeRow | None:
        i = self.recipe_list.currentRow()
        return self._recipes[i] if 0 <= i < len(self._recipes) else None

    def select_recipe(self, row: int) -> None:
        self.recipe_list.setCurrentRow(row)

    def _on_material(self, _row: int) -> None:
        self._show_recipes(self.selected_material())

    def _show_recipes(self, material: MaterialRow | None) -> None:
        self.recipe_list.clear()
        self._recipes = [] if material is None else self.db.recipes(material.id, self.laser_profile)
        for r in self._recipes:
            s = r.settings
            flag = "" if r.verified else "  (unverified starting point)"
            self.recipe_list.addItem(
                f"{r.operation}: {s.speed_mm_min:g} mm/min, {s.power_max_pct:g}%, "
                f"{s.passes} pass(es){flag}"
            )
        self.save_btn.setEnabled(material is not None and self.layer is not None)
        self.apply_btn.setEnabled(False)

    def _on_recipe(self, _row: int) -> None:
        self.apply_btn.setEnabled(self.selected_recipe() is not None and self.layer is not None)

    # ------------------------------------------------------------------ saving
    def save_layer_as_recipe(self, notes: str = "saved from a layer") -> int:
        """Store the layer's settings as a recipe of the selected material for its mode."""
        material, layer = self.selected_material(), self.layer
        if material is None or layer is None:
            raise KerfError("select a material and a layer first")
        rid = self.db.upsert_recipe(
            material.id,
            self.laser_profile,
            ops.recipe_operation(layer),
            layer.settings,
            verified=True,
            notes=notes,
        )
        self.saved_recipe_id = rid
        self._show_recipes(material)
        self.status.setText("Recipe saved.")
        return rid

    def _save_clicked(self) -> None:
        try:
            self.save_layer_as_recipe()
        except KerfError as exc:
            self.status.setText(str(exc))


def run_material_dialog(win: MainWindow) -> None:
    """Open the picker for the Layers panel's current layer and apply the chosen recipe."""
    layer = win.layers_panel.current_layer()
    profile = win.ctx.options.machine or win.ctx.prefs().active_machine
    with win.ctx.materials() as db:
        dlg = MaterialDialog(db, profile, layer, win)
        accepted = dlg.exec() == QDialog.DialogCode.Accepted
        row = dlg.selected_recipe() if accepted else None
    if row is not None:
        win.layers_panel.apply_recipe(row)
