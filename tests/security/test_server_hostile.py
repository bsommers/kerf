"""Job server against hostile or unauthorised clients (A28: SV-02..SV-04, SV-06..SV-08)."""

# ruff: noqa: PT018

from __future__ import annotations

import base64
import errno
import io
import json
import os
import socket
import subprocess
import sys
import time
import zipfile
from collections.abc import Iterator
from pathlib import Path

import pytest

from kerf.app.services import UsageError
from kerf.core.assets import AssetStore
from kerf.core.project import save_project
from kerf.server import protocol
from kerf.server import server as srv
from kerf.server.client import ServerClient
from kerf.server.protocol import SafetyRefused
from kerf.server.queue import MAX_QUEUED
from tests.support.appkit import FakeFarm, run_cli, simple_doc
from tests.support.serverkit import (
    LOOPBACK_V4,
    SAFE,
    Rig,
    motion_lines,
    needs_peercred,
    needs_unix,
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


def _raw_tcp(rig: Rig) -> socket.socket:
    addr = rig.server.tcp_address
    assert addr is not None
    s = socket.create_connection(addr, timeout=10)
    return s


def _reply(s: socket.socket) -> dict[str, object] | None:
    buf = b""
    while not buf.endswith(b"\n"):
        chunk = s.recv(65536)
        if not chunk:
            return None if not buf else json.loads(buf)
        buf += chunk
    return json.loads(buf)  # type: ignore[no-any-return]


def _closed(s: socket.socket) -> bool:
    try:
        return s.recv(1) == b""
    except (ConnectionResetError, BrokenPipeError):
        return True


def _alive(rig: Rig) -> None:
    with rig.unix() as c:
        assert c.call("status")["version"]


# ---------------------------------------------------------------------- SV-02


@pytest.mark.case("SV-02")
def test_tcp_confirm_is_refused_with_safety_and_nothing_moves(rig: Rig) -> None:
    with rig.tcp() as t:
        job = rig.submit(t)  # TCP clients may submit and check
        assert t.call("check", job=job)["ok"] is True
        reply = t.request("confirm", job=job, safety=SAFE)
        assert reply["ok"] is False and reply["error"]["code"] == "safety"  # type: ignore[index]
        with pytest.raises(SafetyRefused):
            t.call("confirm", job=job, safety=SAFE)
    time.sleep(0.3)
    assert rig.server.jobs.get(job).state == "queued"
    assert motion_lines(rig.fake) == []
    ctrl = rig.server.worker._session.controller  # type: ignore[union-attr]
    assert ctrl.safety_ack is False


@pytest.mark.case("SV-02")
def test_unix_confirm_needs_every_safety_answer(rig: Rig) -> None:
    with rig.unix() as c:
        job = rig.submit(c)
        for bad in (None, {}, {**SAFE, "fire_watch": False}, {**SAFE, "eyewear": "yes"},
                    {"eyewear": True, "air_assist": True}):  # fmt: skip
            reply = c.request("confirm", job=job, safety=bad)
            assert reply["error"]["code"] == "safety", bad  # type: ignore[index]
    assert rig.server.jobs.get(job).state == "queued"
    assert motion_lines(rig.fake) == []


@pytest.mark.case("SV-02")
def test_confirm_is_refused_without_peer_credentials(rig: Rig) -> None:
    assert srv.may_confirm("unix", srv.own_uid()) is True
    assert srv.may_confirm("unix", None) is False  # platform without SO_PEERCRED
    assert srv.may_confirm("tcp", srv.own_uid()) is False
    other = (srv.own_uid() or 0) + 1
    assert srv.may_confirm("unix", other) is False


@pytest.mark.case("SV-02")
def test_stop_and_hold_are_allowed_over_tcp(rig: Rig) -> None:
    with rig.tcp() as t:
        assert t.call("hold")["held"] is True
        assert t.call("stop")["stopping"] is False


# ---------------------------------------------------------------------- SV-03


@pytest.mark.case("SV-03")
def test_tcp_without_auth_is_refused_and_closed(rig: Rig) -> None:
    with _raw_tcp(rig) as s:
        s.sendall(protocol.encode({"id": 1, "method": "status", "params": {}}))
        r = _reply(s)
        assert r is not None and r["ok"] is False and r["error"]["code"] == "safety"  # type: ignore[index]
        assert _closed(s)
    _alive(rig)


@pytest.mark.case("SV-03")
@pytest.mark.parametrize("token", ["", "0" * 64, "deadbeef", 12345, None])
def test_tcp_with_wrong_token_is_refused_and_closed(rig: Rig, token: object) -> None:
    with _raw_tcp(rig) as s:
        s.sendall(protocol.encode({"id": "a", "method": "auth", "params": {"token": token}}))
        r = _reply(s)
        assert r is not None and r["ok"] is False and r["error"]["code"] == "safety"  # type: ignore[index]
        assert _closed(s)
    with _raw_tcp(rig) as s:  # a wrong token never opens other methods afterwards
        s.sendall(
            protocol.encode({"id": 1, "method": "auth", "params": {"token": "x" * 64}})
            + protocol.encode({"id": 2, "method": "status", "params": {}})
        )
        r = _reply(s)
        assert r is not None and r["id"] == 1 and r["ok"] is False
        assert _closed(s)  # no reply to the status request
    _alive(rig)


@pytest.mark.case("SV-03")
def test_tcp_with_the_token_works_and_uses_a_constant_time_compare(
    rig: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls: list[tuple[bytes, bytes]] = []
    real = srv.hmac.compare_digest

    def spy(a: bytes, b: bytes) -> bool:
        calls.append((a, b))
        return real(a, b)

    monkeypatch.setattr(srv.hmac, "compare_digest", spy)
    with rig.tcp() as t:
        assert t.call("status")["version"]
    assert len(calls) == 1 and isinstance(calls[0][0], bytes)
    assert rig.server.check_token(rig.token()) is True
    assert rig.server.check_token(rig.token()[:-1] + "0") is (rig.token()[-1] == "0")


@pytest.mark.case("SV-03")
def test_token_is_never_logged(rig: Rig, caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level("DEBUG", logger="kerf")
    with rig.tcp() as t:
        t.call("status")
    with _raw_tcp(rig) as s:
        s.sendall(protocol.encode({"id": 1, "method": "auth", "params": {"token": "secret-x"}}))
        _reply(s)
    text = caplog.text
    assert rig.token() not in text and "secret-x" not in text
    assert "auth" in text


# ---------------------------------------------------------------------- SV-04


@pytest.mark.case("SV-04")
@pytest.mark.parametrize("addr", ["0.0.0.0", "::", "192.0.2.10", "example.org", "", "127.0.0.1x"])
def test_non_loopback_bind_is_refused(addr: str) -> None:
    with pytest.raises(UsageError):
        srv.check_bind(addr)


@pytest.mark.case("SV-04")
def test_loopback_binds_are_accepted() -> None:
    assert srv.check_bind(LOOPBACK_V4) == LOOPBACK_V4
    assert srv.check_bind("localhost") == LOOPBACK_V4
    assert srv.check_bind("::1") == "::1"


@pytest.mark.case("SV-04")
def test_cli_non_loopback_bind_exits_2_and_creates_nothing(tmp_path: Path) -> None:
    from tests.support.appkit import make_ctx

    ctx = make_ctx(tmp_path)
    ctx.runtime_dir = tmp_path / "rt"
    code, _, err = run_cli(ctx, "server", "--bind", "0.0.0.0", "run")
    assert code == 2 and "loopback" in err
    assert not (tmp_path / "rt").exists()
    code, _, _ = run_cli(ctx, "server", "--tcp-port", "70000", "run")
    assert code == 2


@pytest.mark.case("SV-04")
def test_tcp_listener_is_loopback_only(rig: Rig) -> None:
    addr = rig.server.tcp_address
    assert addr is not None and addr[0] == LOOPBACK_V4


# ---------------------------------------------------------------------- SV-06


@pytest.mark.case("SV-06")
def test_oversized_line_gets_an_error_and_the_server_keeps_running(
    rig: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert protocol.MAX_LINE == 16 * 1024 * 1024
    monkeypatch.setattr(protocol, "MAX_LINE", 4096)
    with rig.unix() as c:
        # Small socket buffers (macOS): the server refuses and closes while the rest of the
        # line is still being written. Its error reply is already queued for us.
        try:
            c.send_raw(b"{" + b" " * 9000)
        except OSError as exc:  # macOS may say "not connected" instead of "broken pipe"
            if exc.errno not in (errno.EPIPE, errno.ENOTCONN):
                raise
        r = c.read_reply()
        assert (
            r["ok"] is False and r["error"]["code"] == "usage" and "longer" in r["error"]["message"]
        )
        assert _closed(c.sock)
    _alive(rig)


@pytest.mark.case("SV-06")
@pytest.mark.parametrize(
    "line",
    [
        b"not json",
        b"[1, 2]",
        b'"text"',
        b'{"id": 1}',
        b'{"id": 1, "method": 5}',
        b'{"id": {"a": 1}, "method": "status"}',
        b'{"id": 1, "method": "status", "params": [1]}',
        b'{"id": 1, "method": "status", "extra": true}',
        b'{"id": 1, "method": "status", "params": {"x": NaN}}',
        b"\xff\xfe{}",
        b"[" * 100000 + b"]" * 100000,
    ],
)
def test_malformed_requests_get_usage_errors_and_the_connection_survives(
    rig: Rig, line: bytes
) -> None:
    with rig.unix() as c:
        c.send_raw(line + b"\n")
        r = c.read_reply()
        assert r["ok"] is False and r["error"]["code"] == "usage"
        assert c.call("status")["version"]  # same connection still works


@pytest.mark.case("SV-06")
def test_unknown_method_is_a_usage_error(rig: Rig) -> None:
    with rig.unix() as c:
        for method in ("shutdown", "__init__", "_m_confirm", "x" * 5000, "exec"):
            r = c.request(method)
            assert r["ok"] is False and r["error"]["code"] == "usage"  # type: ignore[index]
            assert r["error"]["message"] == "unknown method"  # type: ignore[index]


def _zip(members: list[tuple[str, bytes]]) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        for name, data in members:
            zf.writestr(name, data)
    return buf.getvalue()


def _project_json(**changes: object) -> bytes:
    raw = json.loads(simple_doc().model_dump_json())
    raw.update(changes)
    return json.dumps(raw).encode()


@pytest.mark.case("SV-06")
@pytest.mark.parametrize(
    ("blob", "code"),
    [
        (_zip([("project.json", _project_json()), ("../evil.txt", b"x")]), "runtime"),
        (_zip([("project.json", _project_json()), ("/abs/evil.txt", b"x")]), "runtime"),
        (_zip([("../project.json", _project_json())]), "runtime"),
        (_zip([("project.json", _project_json(schema_version=2))]), "runtime"),
        (_zip([("project.json", b'{"schema_version": 1, "shapes": 5}')]), "runtime"),
        (b"PK\x05\x06" + b"\x00" * 18, "runtime"),
        (b"not a zip at all", "runtime"),
    ],
)
def test_hostile_projects_are_rejected_and_leave_nothing_behind(
    rig: Rig, blob: bytes, code: str
) -> None:
    qdir = rig.ctx.data_dir / "server" / "queue"
    before = sorted(p.name for p in qdir.rglob("*"))
    with rig.unix() as c:
        r = c.request("submit", project_b64=base64.b64encode(blob).decode(), name="../../x")
        assert r["ok"] is False and r["error"]["code"] == code, r  # type: ignore[index]
        assert c.call("queue")["jobs"] == []
    assert sorted(p.name for p in qdir.rglob("*")) == before
    assert not list((qdir / ".incoming").iterdir())
    assert not (rig.tmp / "x").exists()
    _alive(rig)


@pytest.mark.case("SV-06")
@pytest.mark.parametrize(
    "params",
    [
        {"project_b64": "@@@not base64@@@"},
        {"project_b64": "QUJD\nRA=="},
        {"project_b64": "é"},
        {"project_b64": ""},
        {"project_b64": 5},
        {},
        {"project_b64": "QUJD", "path": "/etc/passwd"},
        {"project_b64": "QUJD", "options": {"origin": "../x"}},
        {"project_b64": "QUJD", "options": {"output": "x"}},
        {"project_b64": "QUJD", "name": ["x"]},
    ],
)
def test_bad_submit_params_are_usage_errors(rig: Rig, params: dict[str, object]) -> None:
    with rig.unix() as c:
        r = c.request("submit", **params)
        assert r["ok"] is False and r["error"]["code"] == "usage", r  # type: ignore[index]


@needs_peercred
@pytest.mark.case("SV-06")
@pytest.mark.parametrize(
    "job", ["../../etc/passwd", "../" + "a" * 32, "A" * 32, "a" * 31, "", 7, None, ["x"]]
)
def test_job_id_path_tricks_are_refused(rig: Rig, job: object) -> None:
    with rig.unix() as c:
        for method in ("check", "preview", "gcode", "cancel"):
            r = c.request(method, job=job)
            assert r["ok"] is False and r["error"]["code"] == "usage", (method, r)  # type: ignore[index]
        r = c.request("confirm", job=job, safety=SAFE)
        assert r["ok"] is False and r["error"]["code"] == "usage"  # type: ignore[index]
        r = c.request("check", job="0" * 32)  # well-formed but unknown
        assert r["ok"] is False and r["error"]["code"] == "runtime"  # type: ignore[index]


@pytest.mark.case("SV-06")
def test_submitted_name_is_metadata_only(rig: Rig) -> None:
    with rig.unix() as c:
        job = rig.submit(c, name="../../evil\x1b[31m\nname")
        rec = rig.job(c, job)
    assert "\x1b" not in rec["name"] and "\n" not in rec["name"]
    assert (rig.ctx.data_dir / "server" / "queue" / job / "project.kerf").is_file()
    assert not (rig.ctx.data_dir / "evil").exists()


# ---------------------------------------------------------------------- SV-07


@pytest.mark.case("SV-07")
def test_queue_limit(rig: Rig) -> None:
    path = rig.tmp / "q.kerf"
    save_project(simple_doc(), AssetStore(), path)
    b64 = base64.b64encode(path.read_bytes()).decode()
    with rig.unix() as c:
        for _ in range(MAX_QUEUED):
            c.call("submit", project_b64=b64)
        r = c.request("submit", project_b64=b64)
        assert r["ok"] is False and r["error"]["code"] == "runtime"  # type: ignore[index]
        assert "full" in r["error"]["message"]  # type: ignore[index]
        first = c.call("queue")["jobs"][0]["id"]
        c.call("cancel", job=first)  # a cancelled job frees a slot
        c.call("submit", project_b64=b64)
    assert rig.server.jobs.waiting() == MAX_QUEUED


@pytest.mark.case("SV-07")
def test_client_limit(rig: Rig) -> None:
    held: list[ServerClient] = []
    try:
        for _ in range(srv.MAX_CLIENTS):
            c = rig.unix()
            held.append(c)
            assert c.call("status")["version"]
        extra = rig.unix()
        try:
            r = extra.read_reply()
            assert r["ok"] is False and "too many clients" in r["error"]["message"]
            assert _closed(extra.sock)
        finally:
            extra.close()
    finally:
        for c in held:
            c.close()
    assert wait_until(lambda: len(rig.server._clients) == 0, 5)
    _alive(rig)


@pytest.mark.case("SV-07")
def test_unauthenticated_limit(rig: Rig) -> None:
    held: list[socket.socket] = []
    try:
        for _ in range(srv.MAX_UNAUTH):
            held.append(_raw_tcp(rig))
        assert wait_until(lambda: rig.server._unauth == srv.MAX_UNAUTH, 5)
        with _raw_tcp(rig) as s:
            r = _reply(s)
            assert r is not None and "unauthenticated" in r["error"]["message"]  # type: ignore[index]
            assert _closed(s)
        with rig.unix() as c:  # the local socket is not affected
            assert c.call("status")["version"]
    finally:
        for s in held:
            s.close()
    assert wait_until(lambda: rig.server._unauth == 0, 5)
    with rig.tcp() as t:
        assert t.call("status")["version"]


@pytest.mark.case("SV-07")
def test_idle_connections_time_out(rig: Rig, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(srv, "IDLE_TIMEOUT_S", 0.3)
    with rig.unix() as c:
        t0 = time.monotonic()
        assert _closed(c.sock)
        assert time.monotonic() - t0 < 5
    _alive(rig)


# ---------------------------------------------------------------------- SV-08


@needs_peercred
@pytest.mark.case("SV-08")
def test_live_preflight_block_refuses_confirm_and_nothing_moves(tmp_path: Path) -> None:
    # $32=0 on the machine: the offline check (profile settings) passes, the live one blocks.
    r = Rig(tmp_path, FakeFarm(settings={32: "0"}))
    try:
        with r.unix() as c:
            job = r.submit(c)
            assert c.call("check", job=job)["ok"] is True
            reply = c.request("confirm", job=job, safety=SAFE)
            assert reply["ok"] is False and reply["error"]["code"] == "safety"  # type: ignore[index]
            assert "LASER_MODE_OFF" in reply["error"]["message"]  # type: ignore[index]
        time.sleep(0.3)
        assert motion_lines(r.fake) == []
        rec = r.server.jobs.get(job)
        assert rec.state == "queued" and "LASER_MODE_OFF" in rec.reason
        ctrl = r.server.worker._session.controller  # type: ignore[union-attr]
        assert ctrl.safety_ack is False
    finally:
        r.close()


@pytest.mark.case("SV-08")
def test_offline_preflight_block_refuses_confirm(rig: Rig) -> None:
    from tests.support.appkit import simple_doc as doc_at

    with rig.unix() as c:
        job = rig.submit(c, doc_at(x=900))  # outside the bed
        chk = c.call("check", job=job)
        assert chk["ok"] is False and any(i["code"] == "OUT_OF_BED" for i in chk["issues"])
        reply = c.request("confirm", job=job, safety=SAFE)
        assert reply["ok"] is False and reply["error"]["code"] == "safety"  # type: ignore[index]
    code, out, _ = run_cli(rig.ctx, "server", "check", job)
    assert code == 3 and "BLOCKED" in out
    time.sleep(0.2)
    assert motion_lines(rig.fake) == []
    assert rig.server.jobs.get(job).state == "queued"


# ------------------------------------------------------- SV-02: confirms from SSH sessions


def _fake_proc(root: Path, chain: list[tuple[int, str, int]], env: bytes = b"HOME=/h\0") -> Path:
    """Build ``/proc``-like files: each (pid, comm, ppid); the first pid gets ``env``."""
    for i, (pid, comm, ppid) in enumerate(chain):
        d = root / str(pid)
        d.mkdir(parents=True)
        d.joinpath("stat").write_text(f"{pid} ({comm}) S {ppid} 1 1 0 -1\n")
        if i == 0:
            d.joinpath("environ").write_bytes(env)
    return root


LOCAL_CHAIN = [(500, "kerf", 400), (400, "bash", 300), (300, "gnome-terminal-", 1)]


@pytest.mark.case("SV-02")
def test_local_terminal_is_not_remote(tmp_path: Path) -> None:
    proc = _fake_proc(tmp_path, LOCAL_CHAIN)
    assert srv.remote_session_reason(500, proc) is None


@pytest.mark.case("SV-02")
@pytest.mark.parametrize("var", ["SSH_CONNECTION", "SSH_CLIENT", "SSH_TTY"])
def test_ssh_environment_is_remote(tmp_path: Path, var: str) -> None:
    proc = _fake_proc(tmp_path, LOCAL_CHAIN, env=b"HOME=/h\0" + var.encode() + b"=x y\0")
    reason = srv.remote_session_reason(500, proc)
    assert reason is not None and var in reason


@pytest.mark.case("SV-02")
@pytest.mark.parametrize(
    "comm",
    [
        "sshd",
        "sshd-session",
        "sshd: me@pts/0",
        "dropbear",
        "mosh-server",
        "tmux: server",
        "screen",
    ],
)
def test_remote_or_multiplexer_ancestor_is_remote(tmp_path: Path, comm: str) -> None:
    chain = [(500, "kerf", 400), (400, "bash", 300), (300, comm, 200), (200, "systemd", 1)]
    proc = _fake_proc(tmp_path, chain)  # env scrubbed: the ancestry still gives it away
    reason = srv.remote_session_reason(500, proc)
    assert reason is not None and comm.split(":")[0] in reason


@pytest.mark.case("SV-02")
def test_unknown_process_fails_closed(tmp_path: Path) -> None:
    assert srv.remote_session_reason(None, tmp_path) is not None
    assert srv.remote_session_reason(0, tmp_path) is not None
    assert srv.remote_session_reason(500, tmp_path) is not None  # no such pid
    proc = _fake_proc(tmp_path / "p", [(500, "kerf", 400)])  # parent vanished
    assert srv.remote_session_reason(500, proc) is not None


@pytest.mark.case("SV-02")
def test_comm_with_parentheses_and_spaces_parses(tmp_path: Path) -> None:
    proc = _fake_proc(tmp_path, [(500, "a) (b", 300), (300, "sshd", 1)])
    reason = srv.remote_session_reason(500, proc)
    assert reason is not None and "sshd" in reason


@pytest.mark.case("SV-02")
@pytest.mark.skipif(not Path("/proc/self/environ").exists(), reason="needs Linux /proc")
def test_real_process_with_ssh_environment_is_remote() -> None:
    env = {"PATH": os.environ.get("PATH", ""), "SSH_CONNECTION": "a 1 b 2"}
    child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"], env=env)
    try:  # /proc/PID/environ reads empty until the exec has settled
        environ = Path(f"/proc/{child.pid}/environ")
        assert wait_until(lambda: environ.read_bytes() != b"", 10)
        reason = srv.remote_session_reason(child.pid)
        assert reason is not None and "SSH_CONNECTION" in reason
    finally:
        child.kill()
        child.wait()


@needs_peercred
@pytest.mark.case("SV-02")
def test_confirm_from_an_ssh_session_is_refused_and_nothing_moves(rig: Rig) -> None:
    seen: list[int | None] = []

    def remote(pid: int | None) -> str | None:
        seen.append(pid)
        return "it was typed in an SSH session (SSH_CONNECTION is set)"

    rig.server.remote_check = remote
    with rig.unix() as c:
        job = rig.submit(c)
        reply = c.request("confirm", job=job, safety=SAFE)
    err = reply["error"]  # type: ignore[index]
    assert err["code"] == "safety" and "SSH" in err["message"], err
    assert seen == [os.getpid()]  # the peer pid comes from the kernel's peer credentials
    assert rig.server.jobs.get(job).state == "queued"
    assert motion_lines(rig.fake) == []
