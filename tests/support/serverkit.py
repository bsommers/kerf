"""Builders for job-server tests: an in-process server on FakeGrbl, clients, waiting helpers."""

from __future__ import annotations

import base64
import contextlib
import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from kerf.core.document import Document
from kerf.grbl.fake import FakeGrbl
from kerf.server.client import ServerClient
from kerf.server.server import Server, ServerOptions
from tests.support.appkit import FakeFarm, make_ctx, simple_doc, write_project

HAS_UNIX = hasattr(socket, "AF_UNIX") and sys.platform != "win32"
needs_unix = pytest.mark.skipif(not HAS_UNIX, reason="the server's Unix socket is POSIX-only")
HAS_PEERCRED = HAS_UNIX and hasattr(socket, "SO_PEERCRED")
# Confirm needs the peer's uid from SO_PEERCRED (Linux); elsewhere the server refuses every
# confirm by design (A28), which test_confirm_is_refused_without_peer_credentials covers.
needs_peercred = pytest.mark.skipif(
    not HAS_PEERCRED, reason="confirm needs SO_PEERCRED peer credentials (Linux)"
)
LOOPBACK_V4 = "127.0.0.1"


def short_dir(tmp_path: Path) -> Path:
    """A runtime base short enough for ``sun_path`` (about 104 bytes)."""
    base = tmp_path / "rt"
    if len(str(base / "kerf" / "server.sock")) <= 90:
        return base
    return Path(tempfile.mkdtemp(prefix="ksv"))


def slow_doc(speed: float = 600.0, x: float = 50.0) -> Document:
    doc = simple_doc(x=x)
    doc.layers[0].settings.speed_mm_min = speed
    return doc


def wait_until(pred: Callable[[], bool], timeout: float = 20.0, step: float = 0.02) -> bool:
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if pred():
            return True
        time.sleep(step)
    return pred()


def motion_lines(fake: FakeGrbl) -> list[str]:
    """Lines that move or power the laser (G0/G1/M3/M4), in the order the fake received them."""
    return [x for x in fake.log if x[:2] in ("G0", "G1", "M3", "M4")]


class Rig:
    """A started server over ``tmp_path`` with a FakeGrbl farm; close() shuts it down."""

    def __init__(
        self,
        tmp_path: Path,
        farm: FakeFarm | None = None,
        *,
        tcp: bool = True,
        port: str | None = "fake://",
        runtime: Path | None = None,
    ) -> None:
        self.tmp = tmp_path
        self.farm = farm or FakeFarm()
        self.ctx = make_ctx(tmp_path, self.farm)
        self.runtime_base = runtime or short_dir(tmp_path)
        self.ctx.runtime_dir = self.runtime_base
        self.ctx.options.port = port
        self.server = Server(self.ctx, ServerOptions(tcp_port=0 if tcp else None))
        # The suite may itself run in an SSH session; SSH refusal has its own tests.
        self.server.remote_check = lambda _pid: None
        self.server.start()
        self._n = 0
        if port is not None:  # the worker connects at start; wait so tests see the session
            assert wait_until(lambda: self.server.worker._session is not None, 15)

    # -- clients ---------------------------------------------------------------------
    def unix(self, timeout: float = 30.0) -> ServerClient:
        return ServerClient.unix(self.server.socket_path, timeout)

    def tcp(self, token: str | None = "", timeout: float = 30.0) -> ServerClient:
        addr = self.server.tcp_address
        assert addr is not None
        tok = self.token() if token == "" else token
        return ServerClient.tcp(addr[0], addr[1], tok, timeout)

    def token(self) -> str:
        return self.server.token_path.read_text(encoding="ascii").strip()

    # -- jobs ------------------------------------------------------------------------
    def project_b64(self, doc: Document | None = None) -> str:
        self._n += 1
        path = write_project(self.tmp / f"in{self._n}.kerf", doc or simple_doc())
        return base64.b64encode(path.read_bytes()).decode("ascii")

    def submit(self, client: ServerClient, doc: Document | None = None, name: str = "t") -> str:
        res = client.call("submit", project_b64=self.project_b64(doc), name=name)
        return str(res["job"])

    def job(self, client: ServerClient, job: str) -> dict[str, Any]:
        jobs = client.call("queue")["jobs"]
        return next(j for j in jobs if j["id"] == job)

    def wait_job(self, job: str, states: set[str], timeout: float = 30.0) -> str:
        last = ""

        def check() -> bool:
            nonlocal last
            with contextlib.suppress(Exception):
                last = self.server.jobs.get(job).state
            return last in states

        assert wait_until(check, timeout), f"job {job} stuck in {last!r}, wanted {states}"
        return last

    @property
    def fake(self) -> FakeGrbl:
        assert self.farm.fakes, "the server never opened the machine port"
        return self.farm.fakes[-1]

    def close(self) -> None:
        self.server.shutdown()
        if not str(self.runtime_base).startswith(str(self.tmp)):
            shutil.rmtree(self.runtime_base, ignore_errors=True)


SAFE = {"eyewear": True, "air_assist": True, "fire_watch": True}


_DETACHED_CONFIRM = """
import json, os, sys, time
sock, job, out, safe = sys.argv[1], sys.argv[2], sys.argv[3], json.loads(sys.argv[4])
first = os.getpid()
if os.fork():
    os._exit(0)
os.setsid()
end = time.monotonic() + 10
while os.getppid() == first and time.monotonic() < end:
    time.sleep(0.01)
from kerf.server.client import ServerClient
try:
    with ServerClient.unix(sock, 30) as c:
        res = {"ok": c.call("confirm", job=job, safety=safe)}
except Exception as exc:  # reported to the test, not raised here
    res = {"error": f"{type(exc).__name__}: {exc}"}
tmp = out + ".tmp"
with open(tmp, "w", encoding="utf-8") as f:
    json.dump(res, f)
os.replace(tmp, out)
"""


def confirm_detached(sock: Path, job: str, out: Path) -> dict[str, Any]:
    """Confirm ``job`` from a detached process with no SSH environment or SSH ancestors.

    A suite run over SSH would otherwise have its confirm refused (by design). The double fork
    reparents the confirming process away from the remote login, which a same-user process can
    always do, so this models a local terminal rather than defeating a real boundary.
    """
    env = {k: v for k, v in os.environ.items() if not k.startswith("SSH_")}
    subprocess.run(
        [sys.executable, "-c", _DETACHED_CONFIRM, str(sock), job, str(out), json.dumps(SAFE)],
        env=env,
        check=True,
        timeout=30,
    )
    assert wait_until(out.exists, 30), "the detached confirm never reported"
    res: dict[str, Any] = json.loads(out.read_text(encoding="utf-8"))
    return res
