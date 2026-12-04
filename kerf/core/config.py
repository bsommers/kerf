"""Persistent configuration: app prefs, machine profiles and layer presets."""

from __future__ import annotations

import importlib.resources as ir
import json
import re
from pathlib import Path
from typing import Annotated, Any, Literal

from platformdirs import user_config_dir
from pydantic import Field, ValidationError, model_validator

from kerf.core.atomic import atomic_write
from kerf.core.document import CutSettings, KerfModel
from kerf.core.errors import KerfError
from kerf.core.machine import MachineProfile

SCHEMA_VERSION = 1
_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$")

Mode = Literal["line", "fill", "image"]


class ConfigError(KerfError):
    """A config file is unreadable, corrupt, from a newer version, or an operation is invalid."""


class AppPrefs(KerfModel):
    schema_version: Literal[1] = 1
    display_unit: Literal["mm", "in"] = "mm"
    active_machine: str = "atomstack-a5"
    last_port: str | None = None
    jog_steps_mm: list[float] = Field(default_factory=lambda: [0.1, 1, 10, 50])
    jog_feed_mm_min: Annotated[float, Field(gt=0, allow_inf_nan=False)] = 3000.0
    recent_files: Annotated[list[str], Field(max_length=10)] = Field(default_factory=list)
    autosave_s: Annotated[int, Field(gt=0)] = 120
    camera_key: str | None = None
    setup_profile: str = "flat"


class LayerPreset(KerfModel):
    name: Annotated[str, Field(min_length=1)]
    mode: Mode
    settings: CutSettings

    def apply(self) -> CutSettings:
        """Return an independent copy of the preset's settings for a layer."""
        return self.settings.model_copy(deep=True)


class PresetLibrary(KerfModel):
    schema_version: Literal[1] = 1
    presets: list[LayerPreset] = Field(default_factory=list)

    @model_validator(mode="after")
    def _unique_names(self) -> PresetLibrary:
        seen: set[tuple[str, str]] = set()
        for p in self.presets:
            key = (p.mode, p.name)
            if key in seen:
                raise ValueError(f"duplicate preset name {p.name!r} for mode {p.mode!r}")
            seen.add(key)
        return self


def _check_id(machine_id: str) -> None:
    if not _ID_RE.fullmatch(machine_id):
        raise ConfigError(f"invalid machine id {machine_id!r}")


def _parse[M: KerfModel](text: str, model: type[M], label: str) -> M:
    try:
        raw = json.loads(text)
    except ValueError as exc:
        raise ConfigError(f"{label}: corrupt JSON ({exc})") from exc
    if not isinstance(raw, dict):
        raise ConfigError(f"{label}: expected a JSON object")
    version = raw.get("schema_version")
    if isinstance(version, int) and version > SCHEMA_VERSION:
        raise ConfigError(
            f"{label}: schema_version {version} is newer than supported ({SCHEMA_VERSION})"
        )
    try:
        return model.model_validate(raw)
    except ValidationError as exc:
        raise ConfigError(f"{label}: invalid content ({exc})") from exc


def _dump(model: KerfModel) -> bytes:
    return (model.model_dump_json(indent=2) + "\n").encode("utf-8")


def _read[M: KerfModel](path: Path, model: type[M]) -> M:
    try:
        text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        raise ConfigError(f"{path.name}: cannot read ({exc})") from exc
    return _parse(text, model, path.name)


class ConfigStore:
    """Reads and writes Kerf configuration under ``root``."""

    def __init__(self, root: Path | None = None) -> None:
        self.root = Path(user_config_dir("kerf")) if root is None else Path(root)

    # -- helpers -------------------------------------------------------
    def _write(self, path: Path, model: KerfModel) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        atomic_write(path, _dump(model))

    @property
    def _machines_dir(self) -> Path:
        return self.root / "machines"

    # -- prefs ---------------------------------------------------------
    def load_prefs(self) -> AppPrefs:
        path = self.root / "prefs.json"
        return _read(path, AppPrefs) if path.exists() else AppPrefs()

    def save_prefs(self, prefs: AppPrefs) -> None:
        self._write(self.root / "prefs.json", prefs)

    # -- machines ------------------------------------------------------
    @staticmethod
    def _bundled() -> dict[str, MachineProfile]:
        out: dict[str, MachineProfile] = {}
        for res in sorted(
            ir.files("kerf.data").joinpath("machines").iterdir(), key=lambda r: r.name
        ):
            if res.name.endswith(".json"):
                prof = _parse(res.read_text(encoding="utf-8"), MachineProfile, res.name)
                out[prof.id] = prof
        return out

    def _user(self) -> dict[str, MachineProfile]:
        out: dict[str, MachineProfile] = {}
        if self._machines_dir.is_dir():
            for path in sorted(self._machines_dir.glob("*.json")):
                prof = _read(path, MachineProfile)
                out[prof.id] = prof
        return out

    def list_machines(self) -> list[MachineProfile]:
        merged = self._bundled()
        merged.update(self._user())
        return list(merged.values())

    def get_machine(self, machine_id: str) -> MachineProfile:
        _check_id(machine_id)
        user_path = self._machines_dir / f"{machine_id}.json"
        if user_path.exists():
            return _read(user_path, MachineProfile)
        bundled = self._bundled()
        if machine_id in bundled:
            return bundled[machine_id]
        raise ConfigError(f"unknown machine profile {machine_id!r}")

    def save_machine(self, profile: MachineProfile) -> None:
        _check_id(profile.id)
        self._write(self._machines_dir / f"{profile.id}.json", profile)

    def delete_machine(self, machine_id: str) -> None:
        _check_id(machine_id)
        user_path = self._machines_dir / f"{machine_id}.json"
        if not user_path.exists():
            if machine_id in self._bundled():
                raise ConfigError(f"machine profile {machine_id!r} is bundled and read-only")
            raise ConfigError(f"unknown machine profile {machine_id!r}")
        user_path.unlink()

    # -- presets -------------------------------------------------------
    def load_presets(self) -> PresetLibrary:
        path = self.root / "presets.json"
        return _read(path, PresetLibrary) if path.exists() else PresetLibrary()

    def save_presets(self, library: PresetLibrary) -> None:
        self._write(self.root / "presets.json", library)

    def add_preset(self, preset: LayerPreset) -> None:
        lib = self.load_presets()
        if any(p.name == preset.name and p.mode == preset.mode for p in lib.presets):
            raise ConfigError(f"preset {preset.name!r} already exists for mode {preset.mode!r}")
        self.save_presets(PresetLibrary(presets=[*lib.presets, preset]))

    def rename_preset(self, name: str, mode: Mode, new_name: str) -> None:
        lib = self.load_presets()
        idx = self._find(lib, name, mode)
        if any(p.name == new_name and p.mode == mode for p in lib.presets):
            raise ConfigError(f"preset {new_name!r} already exists for mode {mode!r}")
        presets = list(lib.presets)
        try:
            presets[idx] = presets[idx].model_copy(update={"name": new_name})
            self.save_presets(
                PresetLibrary.model_validate({"presets": [p.model_dump() for p in presets]})
            )
        except ValidationError as exc:
            raise ConfigError(f"invalid preset name {new_name!r}: {exc}") from exc

    def delete_preset(self, name: str, mode: Mode) -> None:
        lib = self.load_presets()
        idx = self._find(lib, name, mode)
        self.save_presets(PresetLibrary(presets=[p for i, p in enumerate(lib.presets) if i != idx]))

    @staticmethod
    def _find(lib: PresetLibrary, name: str, mode: Mode) -> int:
        for i, p in enumerate(lib.presets):
            if p.name == name and p.mode == mode:
                return i
        raise ConfigError(f"no preset {name!r} for mode {mode!r}")


_OPT_RE = re.compile(r"^\[OPT:([^\]]*)\]")


def apply_probe(profile: MachineProfile, probe: dict[str, Any]) -> MachineProfile:
    """Return a copy of ``profile`` with ``probed`` filled and probed fields marked verified."""
    settings = probe.get("settings", {})
    if not isinstance(settings, dict):
        raise ConfigError("probe: 'settings' must be an object")
    try:
        probed = {int(k): str(v) for k, v in settings.items()}
    except ValueError as exc:
        raise ConfigError(f"probe: bad setting number ({exc})") from exc
    update: dict[str, Any] = {}
    verified = dict(profile.verified)
    try:
        if 30 in probed:
            update["s_max"] = int(float(probed[30]))
            verified["s_max"] = True
        if 22 in probed:
            update["has_homing"] = int(float(probed[22])) != 0
            verified["has_homing"] = True
    except ValueError as exc:
        raise ConfigError(f"probe: non-numeric setting value ({exc})") from exc
    for line in probe.get("build_info", []):
        m = _OPT_RE.match(str(line).strip())
        if m:
            parts = m.group(1).split(",")
            if len(parts) >= 3 and parts[2].strip().isdigit():
                update["rx_buffer"] = int(parts[2])
                verified["rx_buffer"] = True
    data = profile.model_dump()
    data.update(update)
    data["probed"] = probed
    data["verified"] = verified
    try:
        return MachineProfile.model_validate(data)
    except ValidationError as exc:
        raise ConfigError(f"probe: values rejected by profile ({exc})") from exc
