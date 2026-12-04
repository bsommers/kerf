"""Loader for the bundled starting-point material recipes."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

SEED_PATH = Path(__file__).resolve().parent.parent / "data" / "materials_seed.json"
SEED_SOURCE = "seed: starting point — run a test grid"


def load_seed() -> list[dict[str, Any]]:
    """Return the seed materials; every recipe is forced to verified=False with the seed source."""
    data = json.loads(SEED_PATH.read_text(encoding="utf-8"))
    mats: list[dict[str, Any]] = data["materials"]
    for m in mats:
        for r in m.get("recipes", []):
            r["verified"] = False
            r["source"] = SEED_SOURCE
    return mats
