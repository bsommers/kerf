"""AppContext: where config, data and ports come from. Everything is injectable for tests."""

from __future__ import annotations

import os
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from pathlib import Path

from platformdirs import user_data_dir

from kerf.core.config import AppPrefs, ConfigStore
from kerf.core.machine import Fixture, MachineProfile
from kerf.core.units import Unit
from kerf.grbl.ports import PortInfo, list_ports
from kerf.grbl.transport import Transport, open_transport
from kerf.materials.db import MaterialDB
from kerf.vision.source import CameraSource, open_camera

ENV_CONFIG_DIR = "KERF_CONFIG_DIR"
ENV_DATA_DIR = "KERF_DATA_DIR"
ENV_RUNTIME_DIR = "KERF_RUNTIME_DIR"


@dataclass
class GlobalOptions:
    """The global CLI options (A27); the GUI fills the same fields from its own state."""

    machine: str | None = None
    port: str | None = None
    units: Unit | None = None
    json: bool = False
    quiet: bool = False
    verbose: int = 0
    no_color: bool = False


@dataclass
class AppContext:
    config: ConfigStore
    data_dir: Path
    open_transport: Callable[[str, int], Transport] = open_transport
    list_ports: Callable[[], list[PortInfo]] = list_ports
    open_camera: Callable[[str], CameraSource] = open_camera
    options: GlobalOptions = field(default_factory=GlobalOptions)
    runtime_dir: Path | None = None  # replaces $XDG_RUNTIME_DIR for the job server (A28)

    @classmethod
    def from_env(cls, env: Mapping[str, str] | None = None) -> AppContext:
        """Build from ``KERF_CONFIG_DIR`` / ``KERF_DATA_DIR`` / ``KERF_RUNTIME_DIR``; unset means
        the platform default."""
        e = os.environ if env is None else env
        cfg = e.get(ENV_CONFIG_DIR)
        data = e.get(ENV_DATA_DIR)
        run = e.get(ENV_RUNTIME_DIR)
        return cls(
            config=ConfigStore(Path(cfg) if cfg else None),
            data_dir=Path(data) if data else Path(user_data_dir("kerf")),
            runtime_dir=Path(run) if run else None,
        )

    @property
    def materials_path(self) -> Path:
        return self.data_dir / "materials.sqlite"

    def materials(self) -> MaterialDB:
        self.data_dir.mkdir(parents=True, exist_ok=True)
        return MaterialDB(self.materials_path)

    def prefs(self) -> AppPrefs:
        return self.config.load_prefs()

    def unit(self) -> Unit:
        return self.options.units or Unit(self.prefs().display_unit)

    def machine_profile(self) -> MachineProfile:
        return self.config.get_machine(self.options.machine or self.prefs().active_machine)

    def fixture(self, machine: MachineProfile) -> Fixture | None:
        """The active fixture from ``prefs.setup_profile`` (A2)."""
        setup = machine.setup_profiles.get(self.prefs().setup_profile)
        if setup is None or setup.fixture_id is None:
            return None
        return next((f for f in machine.fixtures if f.id == setup.fixture_id), None)
