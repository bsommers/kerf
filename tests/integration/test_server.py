"""Headless job server (A28): the happy path, files and modes, restart, client disconnect."""

# ruff: noqa: PT018

from __future__ import annotations

import builtins
import json
import stat
import sys
from collections.abc import Iterator
from pathlib import Path

import pytest

from kerf.app.context import AppContext
from kerf.app.services import UsageError
from kerf.core.errors import KerfError
from kerf.grbl.controller import ControllerState
from kerf.server.server import Server, ServerOptions, runtime_dir
from tests.support.appkit import FakeFarm, make_ctx, run_cli, write_project
from tests.support.serverkit import (
    SAFE,
    Rig,
    motion_lines,
    needs_peercred,
    needs_unix,
    slow_doc,
    wait_until,
)
from tests.support.timebox import timebox  # noqa: F401  (autouse fixture)

pytestmark = needs_unix


@pytest.fixture
def rig(tmp_path: Path) -> Iterator[Rig]:
    r = Rig(tmp_path)
    try:
        yield r
    finally:
        r.close()


def _mode(p: Path) -> int:
    return stat.S_IMODE(p.lstat().st_mode)


# ---------------------------------------------------------------------- SV-01


@needs_peercred
@pytest.mark.case("SV-01")
def test_submit_queue_check_confirm_runs_to_idle(rig: Rig) -> None:
    with rig.unix() as c:
        job = rig.submit(c, name="coaster")
        q = c.call("queue")["jobs"]
        assert [(j["id"], j["state"], j["name"]) for j in q] == [(job, "queued", "coaster")]
        chk = c.call("check", job=job)
        assert chk["ok"] is True and chk["job"] == job
        assert not any(i["severity"] == "block" for i in chk["issues"])
        assert motion_lines(rig.fake) == []  # nothing moves before the confirm
        res = c.call("confirm", job=job, safety=SAFE)
        assert res == {"job": job, "state": "running"}
    assert rig.wait_job(job, {"done", "failed"}) == "done"
    fake = rig.fake
    assert any(x.startswith("G1") for x in fake.log)
    ctrl = rig.server.worker._session.controller  # type: ignore[union-attr]
    assert wait_until(
        lambda: ctrl.last_status is not None and ctrl.last_status.state.value == "Idle"
    )
    assert ctrl.state is ControllerState.READY
    assert ctrl.safety_ack is False  # the ack lives only as long as the confirmed job
    with rig.unix() as c:
        st = c.call("status")
        assert st["running"] is None and st["machine"]["connected"] is True
        assert rig.job(c, job)["state"] == "done"
        with pytest.raises(UsageError, match="only a queued job"):
            c.call("confirm", job=job, safety=SAFE)  # every job needs its own confirm, once


@pytest.mark.case("SV-01")
def test_preview_and_gcode_methods(rig: Rig) -> None:
    import base64

    with rig.unix() as c:
        job = rig.submit(c)
        png = c.call("preview", job=job, px_per_mm=1)
        assert base64.b64decode(png["png_b64"]).startswith(b"\x89PNG")
        g = c.call("gcode", job=job)
        body = [ln for ln in g["gcode"].splitlines() if ln and not ln.startswith(";")]
        assert body[:3] == ["G21", "G90", "M5 S0"] and g["lines"] > 3
        with pytest.raises(UsageError, match="px_per_mm"):
            c.call("preview", job=job, px_per_mm=1000)
    assert motion_lines(rig.fake) == []


@pytest.mark.case("SV-01")
def test_cli_submit_status_queue_check_cancel_stop(rig: Rig) -> None:
    proj = write_project(rig.tmp / "cli.kerf")
    ctx = rig.ctx
    code, out, _ = run_cli(ctx, "--json", "server", "--name", "viacli", "submit", str(proj))
    assert code == 0, out
    job = json.loads(out)["job"]
    code, out, _ = run_cli(ctx, "server", "queue")
    assert code == 0 and job in out and "viacli" in out
    code, out, _ = run_cli(ctx, "server", "check", job)
    assert code == 0 and "preflight: ok" in out
    code, out, _ = run_cli(ctx, "server", "status")
    assert code == 0 and "running: nothing" in out
    code, out, _ = run_cli(ctx, "server", "cancel", job)
    assert code == 0 and "cancelled" in out
    code, out, _ = run_cli(ctx, "server", "stop")
    assert code == 0
    code, _, err = run_cli(ctx, "server", "check", "../../etc")
    assert code == 2 and "job id" in err
    code, _, _ = run_cli(ctx, "server", "status", "extra")
    assert code == 2


@pytest.mark.case("SV-01")
def test_cli_status_over_tcp_with_token_file(rig: Rig) -> None:
    addr = rig.server.tcp_address
    assert addr is not None
    code, out, err = run_cli(rig.ctx, "server", "--tcp", "--tcp-port", str(addr[1]), "status")
    assert code == 0, err
    assert "machine:" in out


@needs_peercred
@pytest.mark.case("SV-01")
def test_cli_confirm_asks_three_questions_then_runs(
    rig: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    with rig.unix() as c:
        job = rig.submit(c)
    asked: list[str] = []

    class Tty:
        def isatty(self) -> bool:
            return True

    monkeypatch.setattr(sys, "stdin", Tty())
    monkeypatch.setattr(builtins, "input", lambda: asked.append("q") or "yes")
    code, _out, err = run_cli(rig.ctx, "server", "confirm", job)
    assert code == 0, err
    assert len(asked) == 3
    for word in ("eyewear", "air assist", "fire"):
        assert word in err.lower()
    assert rig.wait_job(job, {"done", "failed"}) == "done"


@pytest.mark.case("SV-01")
def test_cli_confirm_refuses_on_any_no(rig: Rig, monkeypatch: pytest.MonkeyPatch) -> None:
    with rig.unix() as c:
        job = rig.submit(c)
    answers = iter(["yes", "no", "yes"])

    class Tty:
        def isatty(self) -> bool:
            return True

    monkeypatch.setattr(sys, "stdin", Tty())
    monkeypatch.setattr(builtins, "input", lambda: next(answers))
    code, _, err = run_cli(rig.ctx, "server", "confirm", job)
    assert code == 3 and "yes" in err
    assert rig.server.jobs.get(job).state == "queued"
    assert motion_lines(rig.fake) == []


@pytest.mark.case("SV-01")
def test_cli_confirm_without_a_terminal_refuses_with_exit_3(rig: Rig) -> None:
    with rig.unix() as c:
        job = rig.submit(c)
    code, out, err = run_cli(rig.ctx, "server", "confirm", job)  # pytest stdin is not a TTY
    assert code == 3 and "terminal" in err and out == ""
    assert rig.server.jobs.get(job).state == "queued"
    assert motion_lines(rig.fake) == []
    code, _, _ = run_cli(rig.ctx, "server", "--yes", "confirm", job)
    assert code == 2  # there is no --yes


# ---------------------------------------------------------------------- SV-05


@pytest.mark.case("SV-05")
def test_socket_token_and_dir_modes(rig: Rig) -> None:
    rt = rig.server.runtime
    assert rt == rig.runtime_base / "kerf"
    assert _mode(rt) == 0o700
    assert stat.S_ISSOCK(rig.server.socket_path.lstat().st_mode)
    assert _mode(rig.server.socket_path) == 0o600
    assert _mode(rig.server.token_path) == 0o600
    tok = rig.token()
    assert len(tok) == 64 and int(tok, 16) >= 0  # 32 random bytes, hex
    qdir = rig.ctx.data_dir / "server" / "queue"
    assert _mode(qdir) == 0o700
    with rig.unix() as c:
        job = rig.submit(c)
    assert _mode(qdir / job) == 0o700
    assert _mode(qdir / job / "project.kerf") == 0o600
    assert _mode(qdir / job / "job.json") == 0o600


@pytest.mark.case("SV-05")
def test_token_is_rewritten_each_start_and_files_removed_on_shutdown(tmp_path: Path) -> None:
    a = Rig(tmp_path / "a")
    first = a.token()
    sock, token = a.server.socket_path, a.server.token_path
    a.close()
    assert not sock.exists() and not token.exists()
    b = Rig(tmp_path / "a", runtime=a.runtime_base)
    try:
        assert b.token() != first
    finally:
        b.close()


@pytest.mark.case("SV-05")
def test_runtime_dir_resolution(tmp_path: Path) -> None:
    ctx = make_ctx(tmp_path)
    assert runtime_dir(ctx, {"XDG_RUNTIME_DIR": "xdg"}) == Path("xdg") / "kerf"
    assert runtime_dir(ctx, {}) == ctx.data_dir / "run"
    ctx.runtime_dir = tmp_path / "rt"
    assert runtime_dir(ctx, {"XDG_RUNTIME_DIR": "xdg"}) == tmp_path / "rt" / "kerf"
    env_ctx = AppContext.from_env({"KERF_RUNTIME_DIR": str(tmp_path / "x")})
    assert env_ctx.runtime_dir == tmp_path / "x"


@pytest.mark.case("SV-05")
def test_second_server_for_the_same_user_is_refused(rig: Rig) -> None:
    ctx = make_ctx(rig.tmp / "other")
    ctx.runtime_dir = rig.runtime_base
    with pytest.raises(KerfError, match="already running"):
        Server(ctx, ServerOptions(tcp_port=None)).start()
    with rig.unix() as c:
        assert c.call("status")["running"] is None  # the first one is untouched


# ---------------------------------------------------------------------- SV-11


@needs_peercred
@pytest.mark.case("SV-11")
def test_restart_clears_confirmations_and_marks_running_interrupted(tmp_path: Path) -> None:
    a = Rig(tmp_path, FakeFarm(time_scale=1.0))
    b: Rig | None = None
    try:
        with a.unix() as c:
            running = a.submit(c, slow_doc(speed=120))  # tens of seconds of motion
            confirmed = a.submit(c)
            queued = a.submit(c)
            assert c.call("confirm", job=running, safety=SAFE)["state"] == "running"
            assert c.call("confirm", job=confirmed, safety=SAFE)["state"] == "confirmed"
        qdir = a.ctx.data_dir / "server" / "queue"
        on_disk = {j: json.loads((qdir / j / "job.json").read_text())["state"]
                   for j in (running, confirmed, queued)}  # fmt: skip
        assert on_disk == {running: "running", confirmed: "confirmed", queued: "queued"}
        # The first server "dies" (its state stays on disk); a new one starts on the same data.
        b = Rig(tmp_path, FakeFarm(), port=None, runtime=tmp_path / "rt2")
        with b.unix() as c:
            states = {j["id"]: j["state"] for j in c.call("queue")["jobs"]}
            st = c.call("status")
        assert states == {running: "interrupted", confirmed: "queued", queued: "queued"}
        assert st["confirmed"] == [] and st["running"] is None and st["waiting"] == 2
        on_disk = {j: json.loads((qdir / j / "job.json").read_text())["state"]
                   for j in (running, confirmed, queued)}  # fmt: skip
        assert on_disk[running] == "interrupted" and on_disk[confirmed] == "queued"
    finally:
        if b is not None:
            b.close()
        a.close()


# ---------------------------------------------------------------------- SV-12


@needs_peercred
@pytest.mark.case("SV-12")
def test_client_disconnect_mid_run_keeps_the_job_and_status_shows_progress(
    tmp_path: Path,
) -> None:
    r = Rig(tmp_path, FakeFarm(time_scale=1.0))
    try:
        with r.unix() as c:
            job = r.submit(c, slow_doc(speed=1200))  # about 3 s of motion
            assert c.call("confirm", job=job, safety=SAFE)["state"] == "running"
        # the confirming client is gone; the job keeps running and is not orphaned
        with r.unix() as c:
            st = c.call("status")
        assert st["running"] is not None and st["running"]["job"] == job
        assert st["running"]["lines"] > 0 and st["running"]["acked"] >= 0
        assert r.server.jobs.get(job).state == "running"
        assert r.wait_job(job, {"done", "failed", "stopped"}, timeout=30) == "done"
        with r.unix() as c:
            assert c.call("status")["running"] is None
            rec = r.job(c, job)
        assert rec["acked"] > 0
    finally:
        r.close()
