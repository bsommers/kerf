"""Job server under stop and shutdown during a burn (A28: SV-09, SV-10)."""

# ruff: noqa: PT018

from __future__ import annotations

import base64
import json
import os
import signal
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest

from kerf.core.errors import KerfError
from kerf.grbl.controller import ControllerState
from kerf.grbl.fake import FakeFaults
from kerf.server.client import ServerClient
from kerf.server.server import run_until_signal
from tests.support.appkit import FakeFarm, write_project
from tests.support.serverkit import (
    SAFE,
    Rig,
    confirm_detached,
    needs_peercred,
    needs_unix,
    short_dir,
    slow_doc,
    wait_until,
)
from tests.support.timebox import timebox  # noqa: F401  (autouse fixture)

pytestmark = needs_unix


def _laser_off_last(log: list[str]) -> None:
    """After the last reset nothing powers or moves the laser again (§5.4c)."""
    assert "RT:HOLD" in log and "RT:RESET" in log
    hold = log.index("RT:HOLD")
    reset = max(i for i, x in enumerate(log) if x == "RT:RESET")
    assert hold < reset
    after = log[reset + 1 :]
    assert not [x for x in after if x[:2] in ("G0", "G1", "M3", "M4")], after


def _start_slow_job(r: Rig) -> str:
    with r.unix() as c:
        job = r.submit(c, slow_doc(speed=120))  # tens of seconds of real-time motion
        assert c.call("confirm", job=job, safety=SAFE)["state"] == "running"
    assert wait_until(lambda: any(x.startswith("G1") for x in r.fake.log), 10)
    return job


# ---------------------------------------------------------------------- SV-09


@needs_peercred
@pytest.mark.case("SV-09")
def test_tcp_stop_during_a_run_safe_stops_with_the_laser_off_last(tmp_path: Path) -> None:
    r = Rig(tmp_path, FakeFarm(time_scale=1.0))
    try:
        job = _start_slow_job(r)
        with r.tcp() as t:
            res = t.call("stop")
        assert res == {"stopping": True, "job": job}
        assert r.wait_job(job, {"stopped", "failed", "done"}, timeout=15) == "stopped"
        _laser_off_last(r.fake.log)
        ctrl = r.server.worker._session.controller  # type: ignore[union-attr]
        assert wait_until(lambda: ctrl.state is ControllerState.READY, 10)
        assert ctrl.safety_ack is False
        with r.tcp() as t:
            st = t.call("status")
        assert st["running"] is None
    finally:
        r.close()


@needs_peercred
@pytest.mark.case("SV-09")
def test_stop_clears_waiting_confirmations(tmp_path: Path) -> None:
    r = Rig(tmp_path, FakeFarm(time_scale=1.0))
    try:
        job = _start_slow_job(r)
        with r.unix() as c:
            nxt = r.submit(c)
            assert c.call("confirm", job=nxt, safety=SAFE)["state"] == "confirmed"
            c.call("stop")
        assert r.wait_job(job, {"stopped"}, timeout=15) == "stopped"
        time.sleep(0.5)  # the worker must not auto-start the next job
        assert r.server.jobs.get(nxt).state == "queued"
        assert r.server.worker.status()["running"] is None
    finally:
        r.close()


@needs_peercred
@pytest.mark.case("SV-09")
def test_alarm_clears_confirmations(tmp_path: Path) -> None:
    r = Rig(tmp_path, FakeFarm(time_scale=1.0, faults=FakeFaults(alarm_after_s=2.0)))
    try:
        job = _start_slow_job(r)
        with r.unix() as c:
            nxt = r.submit(c)
            assert c.call("confirm", job=nxt, safety=SAFE)["state"] == "confirmed"
        assert r.wait_job(job, {"failed", "stopped", "done"}, timeout=15) == "failed"
        assert r.wait_job(nxt, {"queued"}, timeout=5) == "queued"
        assert "alarm" in r.server.jobs.get(nxt).reason
        time.sleep(0.3)
        assert r.server.worker.status()["running"] is None  # nothing auto-started
        ctrl = r.server.worker._session.controller  # type: ignore[union-attr]
        assert ctrl.safety_ack is False
    finally:
        r.close()


@needs_peercred
@pytest.mark.case("SV-09")
def test_confirmation_expires_while_the_machine_is_busy(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from kerf.server import server as srv

    monkeypatch.setattr(srv, "CONFIRM_TTL_S", 0.5)
    r = Rig(tmp_path, FakeFarm(time_scale=1.0))
    try:
        job = _start_slow_job(r)
        with r.unix() as c:
            nxt = r.submit(c)
            assert c.call("confirm", job=nxt, safety=SAFE)["state"] == "confirmed"
        assert r.wait_job(nxt, {"queued"}, timeout=5) == "queued"
        assert "expired" in r.server.jobs.get(nxt).reason
        assert r.server.jobs.get(job).state == "running"
    finally:
        r.close()


# ---------------------------------------------------------------------- SV-10


@needs_peercred
@pytest.mark.case("SV-10")
def test_sigterm_during_a_run_safe_stops_and_removes_socket_and_token(tmp_path: Path) -> None:
    r = Rig(tmp_path, FakeFarm(time_scale=1.0))
    sock, token = r.server.socket_path, r.server.token_path
    try:
        job = _start_slow_job(r)

        def kill() -> None:
            time.sleep(0.2)
            os.kill(os.getpid(), signal.SIGTERM)

        before = signal.getsignal(signal.SIGTERM)
        threading.Thread(target=kill, daemon=True).start()
        t0 = time.monotonic()
        run_until_signal(r.server)  # the real handler: installed in the main thread
        assert time.monotonic() - t0 < 20
        assert signal.getsignal(signal.SIGTERM) == before  # handlers restored
        _laser_off_last(r.fake.log)
        assert not r.fake.is_open  # the port is closed
        assert not sock.exists() and not token.exists()
        rec = r.server.jobs.get(job)
        assert rec.state == "interrupted" and "safe-stopped" in rec.reason
        qfile = r.ctx.data_dir / "server" / "queue" / job / "job.json"
        assert json.loads(qfile.read_text())["state"] == "interrupted"
        with pytest.raises(KerfError, match="not running"):
            ServerClient.unix(sock, 2)
    finally:
        r.close()


@needs_peercred
@pytest.mark.case("SV-10")
def test_sigterm_to_a_kerf_server_process(tmp_path: Path) -> None:
    rt = short_dir(tmp_path)
    env = {
        **os.environ,
        "KERF_CONFIG_DIR": str(tmp_path / "cfg"),
        "KERF_DATA_DIR": str(tmp_path / "data"),
        "KERF_RUNTIME_DIR": str(rt),
        "HOME": str(tmp_path / "home"),
    }
    cmd = [sys.executable, "-m", "kerf", "--port", "fake://?homing=0&time_scale=1", "server",
           "--tcp-port", "0", "run"]  # fmt: skip
    proc = subprocess.Popen(cmd, env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    sock = rt / "kerf" / "server.sock"
    try:
        assert wait_until(sock.exists, 30), proc.stderr.read().decode() if proc.poll() else ""
        proj = write_project(tmp_path / "p.kerf", slow_doc(speed=120))
        with ServerClient.unix(sock, 30) as c:
            st = c.call("status")
            job = c.call("submit", project_b64=base64.b64encode(proj.read_bytes()).decode())["job"]
            assert wait_until(lambda: c.call("status")["machine"]["connected"], 15), st
            # A real server process applies the SSH-session check; confirm as a local terminal.
            res = confirm_detached(sock, job, tmp_path / "confirm.json")
            assert res.get("ok", {}).get("state") == "running", res
            assert c.call("status")["running"]["job"] == job
        time.sleep(0.5)
        proc.send_signal(signal.SIGTERM)
        _out, err = proc.communicate(timeout=30)
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.communicate()
    text = err.decode()
    assert proc.returncode == 0, text
    assert not sock.exists() and not (rt / "kerf" / "server.token").exists()
    qfile = tmp_path / "data" / "server" / "queue" / job / "job.json"
    assert json.loads(qfile.read_text())["state"] == "interrupted"
    assert "safe stop requested" in text and "machine port closed" in text
    assert "server.token" not in text and "project_b64" not in text
