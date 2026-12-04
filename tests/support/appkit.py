"""Shared builders for CLI, batch and service tests: isolated AppContext, fake serial farm."""

from __future__ import annotations

import contextlib
import io
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any

from kerf.app.context import AppContext
from kerf.cli import main
from kerf.core.assets import AssetStore
from kerf.core.config import ConfigStore
from kerf.core.document import CutSettings, Document, Layer, RectShape
from kerf.core.project import save_project
from kerf.grbl.fake import FakeFaults, FakeGrbl
from kerf.grbl.ports import PortInfo
from kerf.grbl.transport import Transport
from tests.support.projects import T0, uid


class FakeFarm:
    """Transport factory handing out FakeGrbl instances; ``fakes`` keeps them for inspection."""

    def __init__(
        self,
        settings: dict[int, str] | None = None,
        faults: FakeFaults | None = None,
        time_scale: float = 0.0,
    ) -> None:
        self.settings = {"22": "0", **{str(k): v for k, v in (settings or {}).items()}}
        self.faults = faults
        self.time_scale = time_scale
        self.fakes: list[FakeGrbl] = []
        self.calls: list[tuple[str, int]] = []

    def __call__(self, port: str, baud: int) -> Transport:
        self.calls.append((port, baud))
        fake = FakeGrbl(
            {int(k): v for k, v in self.settings.items()},
            128,
            self.time_scale,
            faults=self.faults,
        )
        self.fakes.append(fake)
        return fake

    def sent(self) -> list[str]:
        """Text lines the last fake received, minus the connect handshake and realtime bytes."""
        if not self.fakes:
            return []
        return [x for x in self.fakes[-1].log if not x.startswith("RT:") and x not in ("$$", "$I")]


def make_ctx(
    tmp_path: Path,
    farm: Callable[[str, int], Transport] | None = None,
    ports: Sequence[PortInfo] = (),
) -> AppContext:
    """An AppContext whose config, data and material DB all live under ``tmp_path``."""
    kw: dict[str, Any] = {}
    if farm is not None:
        kw["open_transport"] = farm
    return AppContext(
        config=ConfigStore(tmp_path / "cfg"),
        data_dir=tmp_path / "data",
        list_ports=lambda: list(ports),
        **kw,
    )


def simple_doc(x: float = 50.0, name: str = "demo") -> Document:
    st = CutSettings(speed_mm_min=6000, power_max_pct=20)
    return Document(
        id=uid(100),
        name=name,
        shapes=[RectShape(id=uid(1), layer_id="L1", w=20, h=10, transform=(1, 0, 0, 1, x, 50))],
        layers=[Layer(id="L1", name="one", color="#ff0000", mode="line", settings=st)],
        created_at=T0,
        modified_at=T0,
    )


def write_project(path: Path, doc: Document | None = None) -> Path:
    save_project(doc or simple_doc(), AssetStore(), path)
    return path


def run_cli(ctx: AppContext | None, *argv: str) -> tuple[int, str, str]:
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        code = main(list(argv), ctx)
    return code, out.getvalue(), err.getvalue()
