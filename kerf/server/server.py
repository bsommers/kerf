"""The job server (A28): listeners, connections, request dispatch and the machine worker.

Threads: one accept loop per listener, one thread per client connection and one machine worker
that owns the controller session. The accept loops never wait on the machine; a confirmed job
is started on the worker thread through ``JobService.start`` (the only start path, plan 5.4b).
"""

from __future__ import annotations

import base64
import binascii
import contextlib
import hmac
import io
import ipaddress
import logging
import os
import queue as _stdqueue
import secrets
import signal
import socket
import stat
import struct
import threading
import time
from collections.abc import Callable, Mapping
from concurrent.futures import Future
from concurrent.futures import TimeoutError as FutureTimeout
from dataclasses import dataclass, field
from pathlib import Path
from types import FrameType
from typing import Any, Final

from kerf import __version__
from kerf.app.context import AppContext
from kerf.app.services import (
    JobOptions,
    JobService,
    MachineFault,
    MachineSession,
    PreflightBlocked,
    RunningJob,
    UsageError,
    check_offline,
    emit_lines,
    plan_and_transform,
    resolve_port,
)
from kerf.core.errors import KerfError
from kerf.core.geometry import Rect
from kerf.grbl.controller import ControllerState
from kerf.server import protocol
from kerf.server.protocol import (
    LineReader,
    LineTooLong,
    ProtocolError,
    Request,
    SafetyRefused,
    code_for,
    decode_request,
    error_reply,
    ok_reply,
    request_id_of,
)
from kerf.server.queue import (
    CANCELLED,
    CONFIRMED,
    DONE,
    FAILED,
    INTERRUPTED,
    JOB_ID,
    QUEUED,
    RUNNING,
    STOPPED,
    WAITING,
    JobQueue,
    JobRecord,
    check_job_id,
    clean_name,
    clean_options,
)

log = logging.getLogger(__name__)

SOCKET_NAME: Final = "server.sock"
TOKEN_NAME: Final = "server.token"  # noqa: S105 - a file name, not a secret
TOKEN_BYTES: Final = 32
MAX_SOCKET_PATH: Final = 100  # sun_path is 104-108 bytes depending on the OS

# Limits (A28). Module constants so tests can shrink them.
IDLE_TIMEOUT_S = 30.0
MAX_CLIENTS = 16
MAX_UNAUTH = 8
CONFIRM_TTL_S = 120.0
WORKER_CALL_TIMEOUT_S = 120.0
SAFE_STOP_WAIT_S = 8.0
TICK_S = 0.05
ACCEPT_POLL_S = 0.2
MAX_PREVIEW_PX_PER_MM = 10.0
SAFETY_KEYS: Final = ("eyewear", "air_assist", "fire_watch")


# ------------------------------------------------------------------------- locations


def runtime_dir(ctx: AppContext, env: Mapping[str, str] | None = None) -> Path:
    """``<runtime>/kerf``: ``ctx.runtime_dir`` or ``$XDG_RUNTIME_DIR``; else ``<data>/run``."""
    e = os.environ if env is None else env
    if ctx.runtime_dir is not None:
        return Path(ctx.runtime_dir) / "kerf"
    xdg = e.get("XDG_RUNTIME_DIR")
    if xdg:
        return Path(xdg) / "kerf"
    return Path(ctx.data_dir) / "run"


def queue_dir(ctx: AppContext) -> Path:
    return Path(ctx.data_dir) / "server" / "queue"


def check_bind(addr: str) -> str:
    """Return the loopback literal to bind, or raise ``UsageError`` (exit 2) for anything else."""
    if addr == "localhost":
        return "127.0.0.1"
    try:
        ip = ipaddress.ip_address(addr)
    except ValueError:
        raise UsageError(f"--bind {addr!r}: give a loopback address (127.0.0.1 or ::1)") from None
    if not ip.is_loopback:
        raise UsageError(f"--bind {addr}: only loopback addresses are allowed (use an SSH tunnel)")
    return str(ip)


def peer_cred(conn: socket.socket) -> tuple[int, int] | None:
    """``(pid, uid)`` of a Unix-socket peer (``SO_PEERCRED``), or ``None`` where unavailable."""
    opt = getattr(socket, "SO_PEERCRED", None)
    if opt is None:
        return None
    try:
        raw = conn.getsockopt(socket.SOL_SOCKET, opt, struct.calcsize("3i"))
        pid, uid, _gid = struct.unpack("3i", raw)
    except (OSError, struct.error):
        return None
    return int(pid), int(uid)


def peer_uid(conn: socket.socket) -> int | None:
    """The uid of a Unix-socket peer, or ``None`` where it is unavailable."""
    cred = peer_cred(conn)
    return None if cred is None else cred[1]


# Environment variables that mark a process started from a remote login.
REMOTE_ENV: Final = ("SSH_CONNECTION", "SSH_CLIENT", "SSH_TTY")
# Ancestor process names that mean the operator may not be at the machine: remote-login
# daemons, and terminal multiplexers (a local tmux or screen session can be attached over SSH).
REMOTE_PARENTS: Final = frozenset(
    {"sshd", "sshd-session", "sshd-auth", "dropbear", "mosh-server", "tmux", "screen"}
)
_MAX_ANCESTORS: Final = 64


def _proc_stat(proc: Path, pid: int) -> tuple[str, int] | None:
    """``(comm, ppid)`` from ``/proc/PID/stat``; comm may hold spaces and parentheses."""
    try:
        raw = (proc / str(pid) / "stat").read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None
    lo, hi = raw.find("("), raw.rfind(")")
    if lo < 0 or hi < lo:
        return None
    rest = raw[hi + 1 :].split()
    try:
        return raw[lo + 1 : hi], int(rest[1])
    except (IndexError, ValueError):
        return None


def remote_session_reason(pid: int | None, proc: Path = Path("/proc")) -> str | None:
    """Why a confirm from ``pid`` may come from someone away from the machine, or ``None``.

    Fails closed: an unknown pid or an unreadable ``/proc`` is a reason. This stops a confirm
    typed in an SSH session (directly, or in a tmux/screen session that may be attached from
    one); a same-user process that deliberately hides its origin is not something a uid check
    can stop, and the docs say so.
    """
    if pid is None or pid <= 0:
        return "the confirming process could not be identified"
    try:
        env = (proc / str(pid) / "environ").read_bytes()
    except OSError:
        return "the confirming process could not be inspected"
    names = {item.split(b"=", 1)[0].decode("utf-8", "replace") for item in env.split(b"\0") if item}
    for name in REMOTE_ENV:
        if name in names:
            return f"it was typed in an SSH session ({name} is set)"
    cur, seen = pid, 0
    while cur > 1 and seen < _MAX_ANCESTORS:
        st = _proc_stat(proc, cur)
        if st is None:
            return "the confirming process's parents could not be inspected"
        comm, ppid = st
        base = comm.split(":", 1)[0].strip()  # "tmux: server", "sshd: user@pts/0"
        if base in REMOTE_PARENTS:
            return f"it runs under {base}, which may be reached from another computer"
        cur, seen = ppid, seen + 1
    return None


def own_uid() -> int | None:
    fn = getattr(os, "getuid", None)
    return int(fn()) if fn is not None else None


def may_confirm(kind: str, peer: int | None) -> bool:
    """A28: confirm only over the Unix socket, only from a peer with the server's own uid."""
    me = own_uid()
    return kind == "unix" and peer is not None and me is not None and peer == me


def _private_runtime(path: Path) -> Path:
    path.mkdir(mode=0o700, parents=True, exist_ok=True)
    st = path.lstat()
    if stat.S_ISLNK(st.st_mode) or not stat.S_ISDIR(st.st_mode):
        raise KerfError(f"runtime directory {path.name} is not a directory")
    me = own_uid()
    if me is not None and st.st_uid != me:
        raise KerfError(f"runtime directory {path.name} belongs to another user")
    path.chmod(0o700)
    return path


def _write_private(path: Path, data: bytes) -> None:
    """Atomic 0600 write: exclusive temp file in the same directory, fsync, ``os.replace``."""
    tmp = path.with_name(f".{path.name}.{secrets.token_hex(6)}.tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0), 0o600)
    try:
        try:
            os.write(fd, data)
            os.fsync(fd)
        finally:
            os.close(fd)
        os.replace(tmp, path)
    except BaseException:
        with contextlib.suppress(OSError):
            tmp.unlink()
        raise


# ----------------------------------------------------------------------- machine worker


@dataclass
class _Active:
    rec: JobRecord
    run: RunningJob
    session: MachineSession
    stop_requested: bool = False


class MachineWorker:
    """Owns the machine session and the one running job; every start happens on its thread."""

    def __init__(self, ctx: AppContext, jobs: JobQueue) -> None:
        self.ctx = ctx
        self.jobs = jobs
        self._lock = threading.RLock()
        self._session: MachineSession | None = None
        self._active: _Active | None = None
        self._confirmed: dict[str, float] = {}  # job id -> monotonic confirm time
        self._cmds: _stdqueue.SimpleQueue[tuple[Callable[[], Any], Future[Any]]] = (
            _stdqueue.SimpleQueue()
        )
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._main, name="kerf-server-machine", daemon=True)

    # -- lifecycle ---------------------------------------------------------------------
    def start(self) -> None:
        self._thread.start()
        if self.ctx.options.port is not None:
            fut: Future[Any] = Future()
            self._cmds.put((self._connect_quietly, fut))

    def _connect_quietly(self) -> None:
        try:
            self._ensure_session()
        except KerfError as exc:
            log.warning("machine not connected yet: %s", exc)

    def call(self, fn: Callable[[], Any], timeout: float | None = None) -> Any:
        """Run ``fn`` on the worker thread and return its result (exceptions propagate)."""
        if self._stop.is_set():
            raise KerfError("the server is shutting down")
        fut: Future[Any] = Future()
        self._cmds.put((fn, fut))
        try:
            return fut.result(WORKER_CALL_TIMEOUT_S if timeout is None else timeout)
        except FutureTimeout:
            raise KerfError("timed out waiting for the machine worker") from None

    def _main(self) -> None:
        while not self._stop.is_set():
            try:
                fn, fut = self._cmds.get(timeout=TICK_S)
            except _stdqueue.Empty:
                pass
            else:
                if fut.set_running_or_notify_cancel():
                    try:
                        fut.set_result(fn())
                    except BaseException as exc:
                        fut.set_exception(exc)
            try:
                self._tick()
            except Exception:
                log.exception("machine worker tick failed")
        while True:  # fail whatever is still queued
            try:
                _fn, fut = self._cmds.get_nowait()
            except _stdqueue.Empty:
                break
            if fut.set_running_or_notify_cancel():
                fut.set_exception(KerfError("the server is shutting down"))

    def shutdown(self) -> None:
        """Safe-stop a running job (A5: ``!``, wait for Hold, ``^X``), then close the port."""
        self._stop.set()
        self._stop_active("the server shut down; the job was safe-stopped")
        if self._thread.is_alive() and threading.current_thread() is not self._thread:
            self._thread.join(WORKER_CALL_TIMEOUT_S)
        self._stop_active("the server shut down; the job was safe-stopped")  # a late start
        self._wait_stopped()
        with self._lock:
            for jid in list(self._confirmed):
                self._clear_confirmation(jid, "confirmation cleared: the server shut down")
            session, self._session = self._session, None
        if session is not None:
            session.controller.set_safety_ack(False)
            with contextlib.suppress(Exception):
                session.__exit__(None, None, None)
            log.info("machine port closed")

    def _stop_active(self, reason: str) -> None:
        with self._lock:
            act = self._active
            if act is None or act.run.handle.wait(0):
                return
            act.stop_requested = True
            act.rec.reason = reason
            act.session.controller.stop()
        log.info("job %s: safe stop requested", act.rec.id)

    def _wait_stopped(self) -> None:
        with self._lock:
            act = self._active
        if act is None:
            return
        act.run.handle.wait(SAFE_STOP_WAIT_S)
        ctrl = act.session.controller
        end = time.monotonic() + SAFE_STOP_WAIT_S
        while ctrl.state in (ControllerState.RUNNING, ControllerState.PAUSED) and (
            time.monotonic() < end
        ):
            time.sleep(0.02)
        ctrl.set_safety_ack(False)
        state = DONE if act.run.handle.ok else INTERRUPTED
        with self._lock:
            self._active = None
            self.jobs.update(act.rec, state=state, acked=act.run.handle.progress()[0])
        log.info("job %s: %s at shutdown (machine %s)", act.rec.id, state, ctrl.state.value)

    # -- session -----------------------------------------------------------------------
    def _ensure_session(self) -> MachineSession:
        with self._lock:
            ms = self._session
        if ms is not None and ms.controller.state not in (
            ControllerState.DISCONNECTED,
            ControllerState.ERROR,
        ):
            return ms
        if ms is not None:
            self._drop_session()
        if self.ctx.options.port is None:
            raise MachineFault("no machine port: start the server with --port PORT")
        session = MachineSession(self.ctx, resolve_port(self.ctx), self.ctx.machine_profile())
        session.__enter__()
        session.controller.set_safety_ack(False)
        with self._lock:
            self._session = session
        log.info("machine connected")
        return session

    def _drop_session(self) -> None:
        with self._lock:
            ms, self._session = self._session, None
        if ms is not None:
            ms.controller.set_safety_ack(False)
            with contextlib.suppress(Exception):
                ms.__exit__(None, None, None)

    # -- confirmations and starts (worker thread) -------------------------------------
    def confirm(self, rec: JobRecord) -> dict[str, Any]:
        if self._stop.is_set():
            raise KerfError("the server is shutting down")
        if rec.state not in WAITING:
            raise UsageError(f"job {rec.id} is {rec.state}; only a queued job can be confirmed")
        with self._lock:
            busy = self._active is not None
            self._confirmed[rec.id] = time.monotonic()
            self.jobs.update(rec, state=CONFIRMED, reason="")
        if busy:
            log.info("job %s confirmed; waits for the running job", rec.id)
            return {"job": rec.id, "state": CONFIRMED}
        self._start(rec)
        return {"job": rec.id, "state": RUNNING}

    def _start(self, rec: JobRecord) -> None:
        """Start ``rec`` through ``JobService.start`` with the ack from its confirmation."""
        try:
            if self._stop.is_set():
                raise KerfError("the server is shutting down")
            session = self._ensure_session()
            doc, assets = self.jobs.load(rec.id)
            service = JobService(self.ctx, session)
            opts = JobOptions(origin_mode=rec.origin, anchor=rec.anchor)
            run = service.start(doc, assets, opts, confirm_safety=True)
        except BaseException as exc:
            with self._lock:
                if self._session is not None:
                    self._session.controller.set_safety_ack(False)
                self._confirmed.pop(rec.id, None)
                self.jobs.update(rec, state=QUEUED, reason=f"not started: {exc}"[:500])
            log.info("job %s not started: %s", rec.id, type(exc).__name__)
            raise
        with self._lock:
            self._confirmed.pop(rec.id, None)
            self._active = _Active(rec, run, session)
            self.jobs.update(rec, state=RUNNING, lines=run.lines, acked=0, reason="")
        log.info("job %s started (%d lines)", rec.id, run.lines)

    def _clear_confirmation(self, jid: str, reason: str) -> None:
        self._confirmed.pop(jid, None)
        with contextlib.suppress(KerfError):
            rec = self.jobs.get(jid)
            if rec.state == CONFIRMED:
                self.jobs.update(rec, state=QUEUED, reason=reason)

    def clear_confirmations(self, reason: str) -> None:
        with self._lock:
            for jid in list(self._confirmed):
                self._clear_confirmation(jid, reason)

    def _tick(self) -> None:
        with self._lock:
            act = self._active
            session = self._session
        if act is not None:
            acked, _total = act.run.handle.progress()
            act.rec.acked = acked
            if act.run.handle.wait(0):
                self._finish(act)
                act = None
        if session is not None:
            st = session.controller.state
            if st in (ControllerState.ALARM, ControllerState.DISCONNECTED, ControllerState.ERROR):
                if self._confirmed:
                    self.clear_confirmations(f"confirmation cleared: machine {st.value}")
                if st is not ControllerState.ALARM and act is None:
                    self._drop_session()
        now = time.monotonic()
        with self._lock:
            expired = [j for j, t in self._confirmed.items() if now - t > CONFIRM_TTL_S]
            for jid in expired:
                self._clear_confirmation(jid, "confirmation expired while the machine was busy")
            nxt = None
            if self._active is None and self._confirmed and not self._stop.is_set():
                nxt = min(self._confirmed, key=lambda j: self._confirmed[j])
        if nxt is not None:
            try:
                self._start(self.jobs.get(nxt))
            except Exception as exc:
                log.warning("job %s could not start: %s", nxt, exc)

    def _finish(self, act: _Active) -> None:
        handle = act.run.handle
        act.session.controller.set_safety_ack(False)
        if handle.ok:
            state, reason = DONE, ""
        elif self._stop.is_set():
            state, reason = INTERRUPTED, act.rec.reason or "the server shut down"
        elif act.stop_requested:
            state, reason = STOPPED, act.rec.reason or "stopped"
        else:
            state, reason = FAILED, handle.reason or "failed"
        with self._lock:
            if self._active is act:
                self._active = None
            self.jobs.update(act.rec, state=state, reason=reason, acked=handle.progress()[0])
        log.info("job %s finished: %s", act.rec.id, state)

    # -- requests from client threads (never block on the machine) -------------------------
    def stop(self) -> dict[str, Any]:
        """Safe-stop whatever is running (always allowed) and clear waiting confirmations."""
        self.clear_confirmations("confirmation cleared: stop requested")
        with self._lock:
            act = self._active
            session = self._session
            if act is not None:
                act.stop_requested = True
                act.rec.reason = "stopped by a client"
        if session is not None:
            session.controller.stop()
        return {"stopping": act is not None, "job": act.rec.id if act is not None else None}

    def hold(self) -> dict[str, Any]:
        with self._lock:
            session = self._session
        if session is not None:
            session.controller.pause()
        return {"held": session is not None}

    def cancel(self, rec: JobRecord) -> dict[str, Any]:
        with self._lock:
            act = self._active
            if act is not None and act.rec.id == rec.id:
                act.stop_requested = True
                act.rec.reason = "cancelled by a client"
                act.session.controller.stop()
                return {"job": rec.id, "state": "stopping"}
            if rec.state not in WAITING:
                raise UsageError(f"job {rec.id} is {rec.state}; it cannot be cancelled")
            self._confirmed.pop(rec.id, None)
            self.jobs.update(rec, state=CANCELLED, reason="cancelled by a client")
        return {"job": rec.id, "state": CANCELLED}

    def status(self) -> dict[str, Any]:
        with self._lock:
            session, act = self._session, self._active
            confirmed = sorted(self._confirmed, key=lambda j: self._confirmed[j])
        machine: dict[str, Any] = {
            "port": self.ctx.options.port,
            "connected": session is not None,
            "state": session.controller.state.value if session is not None else "disconnected",
            "status": None,
        }
        if session is not None and session.controller.last_status is not None:
            machine["status"] = session.controller.last_status.state.value
        running = None
        if act is not None:
            acked, total = act.run.handle.progress()
            running = {"job": act.rec.id, "name": act.rec.name, "acked": acked, "total": total,
                       "lines": act.run.lines}  # fmt: skip
        return {"machine": machine, "running": running, "confirmed": confirmed}


# ------------------------------------------------------------------------------ server


@dataclass
class ServerOptions:
    bind: str = "127.0.0.1"
    tcp_port: int | None = protocol.DEFAULT_TCP_PORT  # None disables TCP; 0 picks a free port
    unix: bool = True


@dataclass
class _Client:
    conn: socket.socket
    kind: str
    authed: bool
    peer: int | None = None
    pid: int | None = None
    thread: threading.Thread | None = field(default=None, repr=False)


class Server:
    def __init__(self, ctx: AppContext, options: ServerOptions | None = None) -> None:
        self.ctx = ctx
        self.options = options or ServerOptions()
        self.options.bind = check_bind(self.options.bind)
        self.runtime = runtime_dir(ctx)
        self.socket_path = self.runtime / SOCKET_NAME
        # Test seam: the suite itself may run over SSH, so tests replace this check.
        self.remote_check: Callable[[int | None], str | None] = remote_session_reason
        self.token_path = self.runtime / TOKEN_NAME
        self.jobs = JobQueue(queue_dir(ctx))
        self.worker = MachineWorker(ctx, self.jobs)
        self.tcp_address: tuple[str, int] | None = None
        self._token = b""
        self._socket_ino: tuple[int, int] | None = None
        self._closing = threading.Event()
        self._done = False
        self._lock = threading.Lock()
        self._clients: set[int] = set()
        self._client_objs: dict[int, _Client] = {}
        self._unauth = 0
        self._accept_threads: list[threading.Thread] = []
        self._methods: dict[str, Callable[[dict[str, Any], _Client], Any]] = {
            "auth": self._m_auth,
            "status": self._m_status,
            "queue": self._m_queue,
            "submit": self._m_submit,
            "check": self._m_check,
            "preview": self._m_preview,
            "gcode": self._m_gcode,
            "cancel": self._m_cancel,
            "hold": self._m_hold,
            "stop": self._m_stop,
            "confirm": self._m_confirm,
        }

    # -- start / stop --------------------------------------------------------------------
    def start(self) -> Server:
        listeners: list[tuple[socket.socket, str]] = []
        try:
            _private_runtime(self.runtime)
            if self.options.unix and hasattr(socket, "AF_UNIX"):
                listeners.append((self._open_unix(), "unix"))
            self._token = secrets.token_bytes(TOKEN_BYTES).hex().encode("ascii")
            _write_private(self.token_path, self._token + b"\n")
            if self.options.tcp_port is not None:
                listeners.append((self._open_tcp(), "tcp"))
        except BaseException:
            for s, _ in listeners:
                s.close()
            self._remove_files()
            raise
        self.worker.start()
        for s, kind in listeners:
            th = threading.Thread(
                target=self._accept_loop, args=(s, kind), name=f"kerf-server-{kind}", daemon=True
            )
            self._accept_threads.append(th)
            th.start()
        log.info(
            "listening on %s%s",
            "the Unix socket" if any(k == "unix" for _, k in listeners) else "no Unix socket",
            f" and {self.tcp_address[0]} port {self.tcp_address[1]}" if self.tcp_address else "",
        )
        return self

    def _open_unix(self) -> socket.socket:
        path = self.socket_path
        if len(os.fsencode(path)) > MAX_SOCKET_PATH:
            raise KerfError("the runtime directory path is too long for a Unix socket")
        with contextlib.suppress(FileNotFoundError):
            st = path.lstat()
            if not stat.S_ISSOCK(st.st_mode):
                raise KerfError(f"{path.name} exists and is not a socket")
            probe = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)  # type: ignore[attr-defined,unused-ignore]
            try:
                probe.settimeout(1.0)
                probe.connect(str(path))
            except OSError:
                path.unlink()  # stale socket from a server that died
            else:
                raise KerfError("a kerf server is already running for this user")
            finally:
                probe.close()
        s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)  # type: ignore[attr-defined,unused-ignore]
        old = os.umask(0o177)
        try:
            s.bind(str(path))
        except BaseException:
            s.close()
            raise
        finally:
            os.umask(old)
        path.chmod(0o600)
        st = path.lstat()
        self._socket_ino = (st.st_dev, st.st_ino)
        s.listen(32)
        return s

    def _open_tcp(self) -> socket.socket:
        host = self.options.bind
        fam = socket.AF_INET6 if ipaddress.ip_address(host).version == 6 else socket.AF_INET
        assert self.options.tcp_port is not None
        s = socket.create_server((host, self.options.tcp_port), family=fam, backlog=32)
        addr = s.getsockname()
        self.tcp_address = (str(addr[0]), int(addr[1]))
        return s

    def shutdown(self) -> None:
        """Refuse new requests, safe-stop a running job, close the port, remove socket + token."""
        with self._lock:
            if self._done:
                return
            self._done = True
        self._closing.set()
        log.info("shutting down")
        for th in self._accept_threads:
            th.join(2.0)
        self.worker.shutdown()
        with self._lock:
            clients = list(self._client_objs.values())
        for c in clients:
            with contextlib.suppress(OSError):
                c.conn.shutdown(socket.SHUT_RDWR)
        for c in clients:
            if c.thread is not None:
                c.thread.join(2.0)
        self._remove_files()
        log.info("server stopped")

    def _remove_files(self) -> None:
        with contextlib.suppress(OSError):
            st = self.socket_path.lstat()
            if self._socket_ino == (st.st_dev, st.st_ino):
                self.socket_path.unlink()
        with contextlib.suppress(OSError):
            self.token_path.unlink()

    @property
    def closing(self) -> bool:
        return self._closing.is_set()

    # -- connections -----------------------------------------------------------------------
    def _accept_loop(self, lsock: socket.socket, kind: str) -> None:
        lsock.settimeout(ACCEPT_POLL_S)
        try:
            while not self._closing.is_set():
                try:
                    conn, _addr = lsock.accept()
                except TimeoutError:
                    continue
                except OSError:
                    if self._closing.is_set():
                        break
                    time.sleep(ACCEPT_POLL_S)
                    continue
                self._admit(conn, kind)
        finally:
            lsock.close()

    def _refuse(self, conn: socket.socket, code: protocol.ErrorCode, message: str) -> None:
        with contextlib.suppress(OSError):
            conn.settimeout(1.0)
            conn.sendall(error_reply(None, code, message))
        conn.close()

    def _admit(self, conn: socket.socket, kind: str) -> None:
        cred = peer_cred(conn) if kind == "unix" else None
        pid, peer = cred if cred is not None else (None, None)
        me = own_uid()
        if kind == "unix" and peer is not None and me is not None and peer != me:
            log.warning("refused a Unix-socket client with another uid")
            self._refuse(conn, "safety", "this server belongs to another user")
            return
        client = _Client(conn, kind, authed=kind == "unix", peer=peer, pid=pid)
        with self._lock:
            if self._closing.is_set():
                refuse: str | None = "the server is shutting down"
            elif len(self._clients) >= MAX_CLIENTS:
                refuse = f"too many clients (limit {MAX_CLIENTS})"
            elif not client.authed and self._unauth >= MAX_UNAUTH:
                refuse = f"too many unauthenticated clients (limit {MAX_UNAUTH})"
            else:
                refuse = None
                self._clients.add(id(client))
                self._client_objs[id(client)] = client
                if not client.authed:
                    self._unauth += 1
        if refuse is not None:
            log.warning("refused a %s client: %s", kind, refuse)
            self._refuse(conn, "runtime", refuse)
            return
        th = threading.Thread(
            target=self._serve, args=(client,), name="kerf-server-client", daemon=True
        )
        client.thread = th
        th.start()

    def _authenticate(self, client: _Client) -> None:
        with self._lock:
            if not client.authed:
                client.authed = True
                self._unauth -= 1

    def _send(self, client: _Client, data: bytes) -> bool:
        try:
            client.conn.sendall(data)
        except OSError:
            return False
        return True

    def _serve(self, client: _Client) -> None:
        conn = client.conn
        try:
            conn.settimeout(IDLE_TIMEOUT_S)
            reader = LineReader(conn, protocol.MAX_LINE)
            while True:
                try:
                    line = reader.readline()
                except LineTooLong as exc:
                    log.warning("request line too long from a %s client", client.kind)
                    self._send(client, error_reply(None, "usage", str(exc)))
                    break
                except (TimeoutError, OSError):
                    break  # idle timeout, reset or shutdown
                if line is None:
                    break
                if not line.strip():
                    continue
                if self._closing.is_set():
                    self._send(client, error_reply(None, "runtime", "the server is shutting down"))
                    break
                try:
                    req = decode_request(line)
                except ProtocolError as exc:
                    self._send(client, error_reply(request_id_of(line), exc.code, str(exc)))
                    continue
                if not client.authed:
                    if not self._auth_first(client, req):
                        break
                    continue
                if not self._send(client, self._dispatch(req, client)):
                    break
        finally:
            with self._lock:
                self._clients.discard(id(client))
                self._client_objs.pop(id(client), None)
                if not client.authed:
                    self._unauth -= 1
                    client.authed = True  # counted once
            with contextlib.suppress(OSError):
                conn.close()

    def _auth_first(self, client: _Client, req: Request) -> bool:
        """TCP clients must authenticate first; anything else closes the connection."""
        if req.method != "auth":
            log.warning("refused %s request before auth", client.kind)
            self._send(client, error_reply(req.id, "safety", "authenticate first (auth)"))
            return False
        if not self.check_token(req.params.get("token")):
            log.warning("refused a %s client: bad token", client.kind)
            self._send(client, error_reply(req.id, "safety", "authentication failed"))
            return False
        self._authenticate(client)
        log.info("request auth via %s", client.kind)
        return self._send(client, ok_reply(req.id, {"authenticated": True}))

    def check_token(self, given: object) -> bool:
        """Constant-time comparison with the token of this run (A28)."""
        if not isinstance(given, str) or not self._token:
            return False
        return hmac.compare_digest(given.encode("utf-8", "replace"), self._token)

    def _dispatch(self, req: Request, client: _Client) -> bytes:
        handler = self._methods.get(req.method)
        job = req.params.get("job")
        job_txt = job if isinstance(job, str) and JOB_ID.fullmatch(job) else "-"
        if handler is None:
            log.info("request <unknown method> via %s", client.kind)
            return error_reply(req.id, "usage", "unknown method")
        log.info("request %s job=%s via %s", req.method, job_txt, client.kind)
        try:
            result = handler(req.params, client)
        except Exception as exc:
            code = code_for(exc)
            if isinstance(exc, KerfError | ValueError | OSError):
                msg = str(exc) or type(exc).__name__
            else:
                log.exception("internal error in %s", req.method)
                msg = f"internal error ({type(exc).__name__})"
            log.info("request %s job=%s failed: %s", req.method, job_txt, code)
            return error_reply(req.id, code, msg)
        out = ok_reply(req.id, result)
        if len(out) > protocol.MAX_LINE:
            return error_reply(req.id, "runtime", "the reply is larger than the 16 MiB line limit")
        return out

    # -- methods ---------------------------------------------------------------------------
    def _m_auth(self, params: dict[str, Any], client: _Client) -> Any:
        return {"authenticated": True}

    def _m_status(self, params: dict[str, Any], client: _Client) -> Any:
        recs = self.jobs.records()
        return {
            "version": __version__,
            **self.worker.status(),
            "waiting": sum(1 for r in recs if r.state in WAITING),
            "jobs": len(recs),
        }

    def _m_queue(self, params: dict[str, Any], client: _Client) -> Any:
        return {"jobs": [r.public() for r in self.jobs.records()]}

    def _m_submit(self, params: dict[str, Any], client: _Client) -> Any:
        extra = set(params) - {"project_b64", "name", "options"}
        if extra:
            raise UsageError(f"unknown submit field(s): {', '.join(sorted(extra))}")
        b64 = params.get("project_b64")
        if not isinstance(b64, str) or not b64:
            raise UsageError("project_b64 must be a non-empty base64 string")
        try:
            data = base64.b64decode(b64.encode("ascii"), validate=True)
        except (binascii.Error, ValueError, UnicodeEncodeError):
            raise UsageError("project_b64 is not valid base64") from None
        name = clean_name(params.get("name"))
        origin, anchor = clean_options(params.get("options"))
        rec = self.jobs.submit(data, name, origin, anchor)
        log.info("job %s queued (%d bytes)", rec.id, rec.size)
        return {"job": rec.id, "state": rec.state, "name": rec.name}

    def _prepare(self, rec: JobRecord) -> Any:
        doc, assets = self.jobs.load(rec.id)
        machine = self.ctx.machine_profile()
        opts = JobOptions(origin_mode=rec.origin, anchor=rec.anchor)
        return doc, assets, machine, opts

    def _m_check(self, params: dict[str, Any], client: _Client) -> Any:
        rec = self.jobs.get(params.get("job"))
        doc, assets, machine, opts = self._prepare(rec)
        prepared = check_offline(self.ctx, doc, assets, machine, opts)
        rows = [{"code": i.code, "severity": i.severity, "message": i.message}
                for i in prepared.issues]  # fmt: skip
        plan = prepared.plan
        b = plan.bounds
        return {
            "job": rec.id,
            "ok": not any(r["severity"] == "block" for r in rows),
            "issues": rows,
            "planner_warnings": [{"code": w.code, "message": w.message} for w in plan.warnings],
            "est_seconds": plan.est_seconds,
            "bounds": None if b is None else [b.x0, b.y0, b.x1, b.y1],
        }

    def _m_preview(self, params: dict[str, Any], client: _Client) -> Any:
        rec = self.jobs.get(params.get("job"))
        ppm = params.get("px_per_mm", 2.0)
        if isinstance(ppm, bool) or not isinstance(ppm, int | float):
            raise UsageError("px_per_mm must be a number")
        if not 0.01 <= float(ppm) <= MAX_PREVIEW_PX_PER_MM:
            raise UsageError(f"px_per_mm must be between 0.01 and {MAX_PREVIEW_PX_PER_MM:g}")
        doc, assets, machine, opts = self._prepare(rec)
        _, plan, _ = plan_and_transform(doc, assets, machine, opts, None)
        lines = emit_lines(plan, machine)
        from kerf.gcode.parse import parse_gcode
        from kerf.gcode.render import render_preview

        rot = doc.rotary
        y_scale = rot.y_scale if rot is not None and rot.enabled else 1.0
        moves = list(parse_gcode(lines, y_scale=y_scale))  # preview = output (D4)
        img = render_preview(moves, Rect(0.0, 0.0, machine.bed_w_mm, machine.bed_h_mm), float(ppm))
        buf = io.BytesIO()
        img.save(buf, format="PNG")
        return {"job": rec.id, "png_b64": base64.b64encode(buf.getvalue()).decode("ascii"),
                "width_px": img.size[0], "height_px": img.size[1]}  # fmt: skip

    def _m_gcode(self, params: dict[str, Any], client: _Client) -> Any:
        rec = self.jobs.get(params.get("job"))
        doc, assets, machine, opts = self._prepare(rec)
        _, plan, _ = plan_and_transform(doc, assets, machine, opts, None)
        lines = emit_lines(plan, machine)
        return {"job": rec.id, "lines": len(lines), "gcode": "\n".join(lines) + "\n"}

    def _m_cancel(self, params: dict[str, Any], client: _Client) -> Any:
        rec = self.jobs.get(params.get("job"))
        return self.worker.cancel(rec)

    def _m_hold(self, params: dict[str, Any], client: _Client) -> Any:
        return self.worker.hold()

    def _m_stop(self, params: dict[str, Any], client: _Client) -> Any:
        return self.worker.stop()

    def _m_confirm(self, params: dict[str, Any], client: _Client) -> Any:
        if not may_confirm(client.kind, client.peer):
            raise SafetyRefused(
                "confirm is accepted only on the local Unix socket from the server's own user"
            )
        why = self.remote_check(client.pid)
        if why is not None:
            log.warning("refused a confirm: %s", why)
            raise SafetyRefused(
                f"confirm refused: {why}. Confirm in a terminal opened at the laser's computer"
            )
        safety = params.get("safety")
        if not isinstance(safety, dict) or any(safety.get(k) is not True for k in SAFETY_KEYS):
            raise SafetyRefused("confirm needs eyewear, air_assist and fire_watch all answered yes")
        rec = self.jobs.get(check_job_id(params.get("job")))
        if rec.state not in WAITING:
            raise UsageError(f"job {rec.id} is {rec.state}; only a queued job can be confirmed")
        doc, assets, machine, opts = self._prepare(rec)
        offline = check_offline(self.ctx, doc, assets, machine, opts)
        blocks = [i for i in offline.issues if i.severity == "block"]
        if blocks:
            raise PreflightBlocked(blocks)
        return self.worker.call(lambda: self.worker.confirm(self.jobs.get(rec.id)))


# --------------------------------------------------------------------------- run loop


def run_until_signal(server: Server, stop: threading.Event | None = None) -> None:
    """Block until SIGTERM/SIGINT (or ``stop``), then shut ``server`` down safely."""
    ev = stop or threading.Event()
    installed: dict[int, Any] = {}

    def handler(signum: int, _frame: FrameType | None) -> None:
        ev.set()

    if threading.current_thread() is threading.main_thread():
        for name in ("SIGTERM", "SIGINT"):
            sig = getattr(signal, name, None)
            if sig is not None:
                installed[sig] = signal.signal(sig, handler)
    try:
        while not ev.wait(0.2):
            pass
        log.info("signal received")
    finally:
        try:
            server.shutdown()
        finally:
            for sig, old in installed.items():
                signal.signal(sig, old)


__all__ = [
    "CANCELLED",
    "CONFIRMED",
    "DONE",
    "FAILED",
    "INTERRUPTED",
    "QUEUED",
    "RUNNING",
    "STOPPED",
    "MachineWorker",
    "Server",
    "ServerOptions",
    "check_bind",
    "may_confirm",
    "peer_cred",
    "peer_uid",
    "remote_session_reason",
    "run_until_signal",
    "runtime_dir",
]
