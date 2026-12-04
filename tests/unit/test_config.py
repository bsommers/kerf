"""Tests for kerf.core.config: prefs, machine profiles, layer presets (M-01..M-04)."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from pydantic import ValidationError

from kerf.core import config as config_mod
from kerf.core.config import (
    AppPrefs,
    ConfigError,
    ConfigStore,
    LayerPreset,
    PresetLibrary,
    apply_probe,
)
from kerf.core.document import CutSettings
from kerf.core.errors import KerfError
from kerf.core.machine import MachineProfile
from kerf.core.units import Unit, format_length, parse_length

PROBE = Path(__file__).resolve().parent.parent / "fixtures" / "a5-probe.sample.json"


def _load(store: ConfigStore, name: str) -> object:
    if name == "prefs.json":
        return store.load_prefs()
    if name == "presets.json":
        return store.load_presets()
    return store.get_machine("custom")


@pytest.fixture
def store(tmp_path: Path) -> ConfigStore:
    return ConfigStore(tmp_path)


def _profile(**kw: Any) -> MachineProfile:
    base: dict[str, Any] = {
        "id": "custom",
        "name": "Custom",
        "vendor": "v",
        "model": "m",
        "bed_w_mm": 300.0,
        "bed_h_mm": 200.0,
    }
    base.update(kw)
    return MachineProfile(**base)


def _cs(speed: float = 1000.0, power: float = 50.0) -> CutSettings:
    return CutSettings(speed_mm_min=speed, power_max_pct=power)


@pytest.mark.case("M-01")
def test_bed_inches_roundtrip() -> None:
    mm = parse_length("15.75 in", Unit.MM)
    p = _profile(bed_w_mm=mm)
    assert p.bed_w_mm == pytest.approx(400.05)
    assert format_length(p.bed_w_mm, Unit.IN) == "15.750 in"


@pytest.mark.case("M-01")
def test_bed_inches_persist(store: ConfigStore) -> None:
    store.save_machine(_profile(bed_w_mm=parse_length("15.75 in", Unit.MM)))
    assert store.get_machine("custom").bed_w_mm == pytest.approx(400.05)


@pytest.mark.case("M-02")
def test_bundled_a5_loads(store: ConfigStore) -> None:
    ids = [m.id for m in store.list_machines()]
    assert "atomstack-a5" in ids
    a5 = store.get_machine("atomstack-a5")
    assert (a5.bed_w_mm, a5.bed_h_mm) == (400.0, 410.0)
    assert a5.origin == "front_left"
    assert a5.s_max == 1000
    assert a5.baud == 115200
    assert a5.has_homing is False
    assert a5.laser_optical_w == 5.5
    assert a5.air == "manual"
    fx = a5.fixtures[0]
    assert fx.id == "honeycomb-380x284"
    assert (fx.w_mm, fx.h_mm, fx.height_mm) == (380.0, 284.0, 22.0)
    assert fx.x_mm == pytest.approx((400.0 - 380.0) / 2)
    assert fx.y_mm == pytest.approx((410.0 - 284.0) / 2)
    r3 = a5.rotaries[0]
    assert r3.id == "r3"
    assert r3.steps_per_rev == 3200
    assert r3.roller_diameter_mm == 20
    assert set(a5.setup_profiles) == {"flat", "honeycomb", "rotary"}
    assert a5.setup_profiles["honeycomb"].fixture_id == "honeycomb-380x284"
    assert a5.setup_profiles["flat"].fixture_id is None
    assert not any(a5.verified.values())


@pytest.mark.case("M-02")
def test_user_overrides_bundled_by_id(store: ConfigStore) -> None:
    a5 = store.get_machine("atomstack-a5")
    store.save_machine(a5.model_copy(update={"name": "My A5"}))
    assert store.get_machine("atomstack-a5").name == "My A5"
    listed = [m for m in store.list_machines() if m.id == "atomstack-a5"]
    assert len(listed) == 1
    assert listed[0].name == "My A5"
    assert (store.root / "machines" / "atomstack-a5.json").is_file()
    store.delete_machine("atomstack-a5")
    assert store.get_machine("atomstack-a5").name != "My A5"


@pytest.mark.case("M-02")
def test_bundled_read_only(store: ConfigStore) -> None:
    with pytest.raises(ConfigError):
        store.delete_machine("atomstack-a5")
    with pytest.raises(ConfigError):
        store.delete_machine("nope")
    store.save_machine(_profile())
    store.delete_machine("custom")
    assert all(m.id != "custom" for m in store.list_machines())
    with pytest.raises(ConfigError):
        store.get_machine("custom")


@pytest.mark.case("M-02")
def test_save_never_writes_package_data(store: ConfigStore) -> None:
    import importlib.resources as ir

    pkg = ir.files("kerf.data").joinpath("machines")
    before = sorted(p.name for p in pkg.iterdir())
    store.save_machine(_profile(id="zzz-new"))
    assert sorted(p.name for p in pkg.iterdir()) == before


@pytest.mark.case("M-03")
@pytest.mark.parametrize(
    "kw",
    [
        {"bed_w_mm": 0.0},
        {"bed_h_mm": -1.0},
        {"s_max": 0},
        {"origin": "middle"},
        {"baud": 12345},
        {"baud": 0},
    ],
)
def test_invalid_profiles(kw: dict[str, Any]) -> None:
    with pytest.raises(ValidationError):
        _profile(**kw)


@pytest.mark.case("M-03")
@pytest.mark.parametrize(
    "baud", [9600, 19200, 38400, 57600, 115200, 230400, 250000, 460800, 921600]
)
def test_standard_bauds(baud: int) -> None:
    assert _profile(baud=baud).baud == baud


@pytest.mark.case("M-03")
def test_unsafe_profile_id_rejected(store: ConfigStore) -> None:
    with pytest.raises(ConfigError):
        store.save_machine(_profile(id="../evil"))
    with pytest.raises(ConfigError):
        store.get_machine("../evil")


@pytest.mark.case("M-04")
def test_presets_save_load(store: ConfigStore) -> None:
    assert store.load_presets().presets == []
    lib = PresetLibrary(presets=[LayerPreset(name="Birch 3mm", mode="line", settings=_cs())])
    store.save_presets(lib)
    assert store.load_presets() == lib


@pytest.mark.case("M-04")
def test_duplicate_name_per_mode_rejected() -> None:
    a = LayerPreset(name="x", mode="line", settings=_cs())
    with pytest.raises(ValidationError):
        PresetLibrary(presets=[a, a.model_copy()])
    # same name in another mode is fine
    PresetLibrary(presets=[a, LayerPreset(name="x", mode="fill", settings=_cs())])


@pytest.mark.case("M-04")
def test_rename_delete_and_add(store: ConfigStore) -> None:
    store.add_preset(LayerPreset(name="a", mode="line", settings=_cs()))
    store.add_preset(LayerPreset(name="b", mode="line", settings=_cs()))
    with pytest.raises(ConfigError):
        store.add_preset(LayerPreset(name="a", mode="line", settings=_cs()))
    with pytest.raises(ConfigError):
        store.rename_preset("a", "line", "b")
    with pytest.raises(ConfigError):
        store.rename_preset("zz", "line", "c")
    store.rename_preset("a", "line", "c")
    assert [p.name for p in store.load_presets().presets] == ["c", "b"]
    store.delete_preset("b", "line")
    assert [p.name for p in store.load_presets().presets] == ["c"]
    with pytest.raises(ConfigError):
        store.delete_preset("b", "line")


@pytest.mark.case("M-04")
def test_apply_preset_copies_settings() -> None:
    preset = LayerPreset(name="p", mode="line", settings=_cs(1200.0, 70.0))
    applied = preset.apply()
    assert applied == preset.settings
    assert applied is not preset.settings
    applied.power_max_pct = 10.0
    assert preset.settings.power_max_pct == 70.0


def test_prefs_defaults_and_roundtrip(store: ConfigStore) -> None:
    prefs = store.load_prefs()
    assert prefs == AppPrefs()
    assert prefs.active_machine == "atomstack-a5"
    assert prefs.setup_profile == "flat"
    assert prefs.jog_steps_mm == [0.1, 1, 10, 50]
    prefs.display_unit = "in"
    prefs.last_port = "ttyUSB0"
    store.save_prefs(prefs)
    assert store.load_prefs() == prefs
    on_disk = json.loads((store.root / "prefs.json").read_text())
    assert on_disk["schema_version"] == 1


def test_prefs_recent_files_capped() -> None:
    with pytest.raises(ValidationError):
        AppPrefs(recent_files=[f"f{i}" for i in range(11)])


def test_default_root_uses_platformdirs(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setattr(config_mod, "user_config_dir", lambda *_a, **_k: str(tmp_path / "cfg"))
    assert ConfigStore().root == tmp_path / "cfg"


@pytest.mark.parametrize("name", ["prefs.json", "presets.json", "machines/custom.json"])
def test_corrupt_file_raises_and_is_preserved(store: ConfigStore, name: str) -> None:
    path = store.root / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("{not json")
    with pytest.raises(ConfigError, match=path.name):
        _load(store, name)
    assert path.read_text() == "{not json"
    assert issubclass(ConfigError, KerfError)


def test_corrupt_user_machine_listing_raises(store: ConfigStore) -> None:
    (store.root / "machines").mkdir(parents=True)
    (store.root / "machines" / "bad.json").write_text("[]")
    with pytest.raises(ConfigError, match=r"bad\.json"):
        store.list_machines()


@pytest.mark.parametrize("name", ["prefs.json", "presets.json", "machines/custom.json"])
def test_future_schema_version(store: ConfigStore, name: str) -> None:
    path = store.root / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"schema_version": 2}))
    with pytest.raises(ConfigError, match="schema_version"):
        _load(store, name)
    assert json.loads(path.read_text()) == {"schema_version": 2}


def test_invalid_content_is_config_error(store: ConfigStore) -> None:
    (store.root).mkdir(parents=True, exist_ok=True)
    (store.root / "prefs.json").write_text(json.dumps({"schema_version": 1, "autosave_s": "x"}))
    with pytest.raises(ConfigError, match=r"prefs\.json"):
        store.load_prefs()


def test_writes_use_atomic_write(store: ConfigStore, monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[Path] = []
    real = config_mod.atomic_write

    def spy(path: Path, data: bytes) -> None:
        calls.append(path)
        real(path, data)

    monkeypatch.setattr(config_mod, "atomic_write", spy)
    store.save_prefs(AppPrefs())
    store.save_presets(PresetLibrary(presets=[]))
    store.save_machine(_profile())
    names = [p.name for p in calls]
    assert names == ["prefs.json", "presets.json", "custom.json"]


def test_failed_write_keeps_old_file(store: ConfigStore, monkeypatch: pytest.MonkeyPatch) -> None:
    store.save_prefs(AppPrefs(display_unit="in"))

    def boom(path: Path, data: bytes) -> None:
        raise OSError("disk full")

    monkeypatch.setattr(config_mod, "atomic_write", boom)
    with pytest.raises(OSError, match="disk full"):
        store.save_prefs(AppPrefs(display_unit="mm"))
    monkeypatch.undo()
    assert store.load_prefs().display_unit == "in"


def test_apply_probe_sample() -> None:
    probe = json.loads(PROBE.read_text())
    assert probe["note"] == "synthetic sample, not from hardware"
    base = _profile(s_max=500, has_homing=True, rx_buffer=64)
    out = apply_probe(base, probe)
    assert out.s_max == 1000
    assert out.has_homing is False
    assert out.rx_buffer == 128
    assert out.verified["s_max"]
    assert out.verified["has_homing"]
    assert out.verified["rx_buffer"]
    assert out.probed is not None
    assert out.probed[30] == "1000"
    assert base.s_max == 500
    assert base.probed is None


def test_apply_probe_homing_on_and_partial() -> None:
    out = apply_probe(_profile(), {"settings": {"22": "1"}, "build_info": []})
    assert out.has_homing is True
    assert out.verified.get("has_homing") is True
    assert "s_max" not in out.verified
    assert "rx_buffer" not in out.verified


def test_apply_probe_bad_values() -> None:
    with pytest.raises(ConfigError):
        apply_probe(_profile(), {"settings": {"30": "abc"}})
    with pytest.raises(ConfigError):
        apply_probe(_profile(), {"settings": "nope"})
