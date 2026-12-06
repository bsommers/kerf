"""GRBL controller: one I/O thread, a thread-safe public API and typed events.

Threading model
---------------
* One daemon I/O thread owns transport reads, line writes, status polling, the streamer and every
  state change. Public methods run on caller threads; they validate, then hand a closure to the
  thread through an inbound queue (``_cmds``). Callbacks (``on_event``) and ``Future`` resolution
  also happen on the I/O thread.
* Realtime bytes (``!``, ``~``, ``0x85``, ``0x9E``, ``?``) go straight to
  ``Transport.write_realtime`` from whichever thread asks. They never wait on the line-write lock.
* ``clock`` drives the laser auto-off timer and the job-completion warning. Transport-level waits
  (banner, hold polling, status stall) use ``time.monotonic`` so a frozen test clock cannot hang
  the safe-stop path.
"""

from __future__ import annotations

import contextlib
import functools
import logging
import math
import queue
import re
import threading
import time
from collections import deque
from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence
from concurrent.futures import Future, InvalidStateError
from dataclasses import dataclass
from enum import StrEnum
from types import MappingProxyType
from typing import Any, Literal

from kerf.core.errors import (
    BusyError,
    CapabilityError,
    ConnectError,
    ConsoleBlockedError,
    GrblCommandError,
    KerfError,
    SafetyAckRequired,
    StreamerDesync,
)
from kerf.core.geometry import Rect
from kerf.core.machine import MachineProfile
from kerf.grbl.protocol import (
    RT,
    Alarm,
    Bracket,
    Error,
    GrblMsg,
    MachineState,
    Ok,
    Setting,
    Status,
    StatusReport,
    Unknown,
    Welcome,
    describe_alarm,
    describe_error,
    parse_line,
)
from kerf.grbl.streamer import Streamer, iter_stream_lines, strip_gcode_line
from kerf.grbl.transport import Transport, TransportClosed

log = logging.getLogger(__name__)

# Tunables (module level so tests can shorten them).
BANNER_TIMEOUT_S = 2.5
HANDSHAKE_TIMEOUT_S = 5.0
HOLD_TIMEOUT_S = 2.0
RESET_BANNER_TIMEOUT_S = 3.0
STATUS_TIMEOUT_S = 2.0
READ_SLICE_S = 0.02
JOIN_TIMEOUT_S = 15.0
DEFAULT_S_MAX = 1000
DEFAULT_FIRE_MAX_PCT = 1.0
DEFAULT_FIRE_MAX_S = 10.0
COMPLETION_SLACK_S = 30.0


class ControllerState(StrEnum):
    DISCONNECTED = "disconnected"
    CONNECTING = "connecting"
    READY = "ready"
    RUNNING = "running"
    PAUSED = "paused"
    ALARM = "alarm"
    ERROR = "error"


# ---- events ------------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class StateChanged:
    old: ControllerState
    new: ControllerState


@dataclass(frozen=True, slots=True)
class StatusUpdated:
    report: StatusReport


@dataclass(frozen=True, slots=True)
class LineAcked:
    index: int  # source (file) line index of the acknowledged line


@dataclass(frozen=True, slots=True)
class GrblErrorEvent:
    line_index: int | None  # source (file) line index; None for non-job lines
    code: int
    text: str


@dataclass(frozen=True, slots=True)
class AlarmEvent:
    code: int
    text: str


@dataclass(frozen=True, slots=True)
class JobFinished:
    ok: bool
    reason: str


@dataclass(frozen=True, slots=True)
class ConsoleLine:
    direction: Literal["tx", "rx", "warn"]
    text: str


@dataclass(frozen=True, slots=True)
class Disconnected:
    reason: str


ControllerEvent = (
    StateChanged
    | StatusUpdated
    | LineAcked
    | GrblErrorEvent
    | AlarmEvent
    | JobFinished
    | ConsoleLine
    | Disconnected
)


# ---- console filter (A1) -------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class Allowed:
    pass


@dataclass(frozen=True, slots=True)
class Blocked:
    reason: str


_WORD = re.compile(r"([A-Z])([-+]?(?:\d+\.?\d*|\.\d+))")
_SETTING_WRITE = re.compile(r"\$\d+=")


def console_filter(line: str, state: ControllerState, ack: bool) -> Allowed | Blocked:
    """Decide whether a console line may be sent (plan A1).

    ``$RST``, ``$N`` and ``$n=`` are always blocked (settings go through ``write_setting``).
    Laser or motion words (``M3``, ``M4``, ``S<n>`` with n>0, ``G0``, ``G1``) need the session
    safety acknowledgement and the READY state.
    """
    text = strip_gcode_line(line)
    if not text:
        return Blocked("empty line")
    if any(ord(c) < 32 or ord(c) > 126 for c in text):
        return Blocked("control or non-ASCII character")
    norm = text.upper().replace(" ", "")
    if norm.startswith("$RST"):
        return Blocked("$RST is not allowed from the console")
    if norm.startswith("$N"):
        return Blocked("startup blocks ($N) are not allowed from the console")
    if _SETTING_WRITE.match(norm):
        return Blocked("setting writes must go through write_setting")
    if norm.startswith("$"):
        return Allowed()
    why: str | None = None
    for letter, val in _WORD.findall(norm):
        v = float(val)
        if letter == "M" and v in (3.0, 4.0):
            why = f"M{int(v)} fires the laser"
        elif letter == "S" and v > 0:
            why = "S>0 sets laser power"
        elif letter == "G" and v in (0.0, 1.0):
            why = f"G{int(v)} moves the machine"
        if why:
            break
    if why and not (ack and state is ControllerState.READY):
        return Blocked(f"{why}: needs the safety acknowledgement and the READY state")
    return Allowed()


# ---- internals -----------------------------------------------------------------------------


def _resolve(fut: Future[Any], value: Any) -> None:
    if not fut.done():
        with contextlib.suppress(InvalidStateError):
            fut.set_result(value)


def _fail(fut: Future[Any], exc: BaseException) -> None:
    if not fut.done():
        with contextlib.suppress(InvalidStateError):
            fut.set_exception(exc)


def _fmt(v: float) -> str:
    s = f"{v:.3f}".rstrip("0").rstrip(".")
    return "0" if s in ("", "-0") else s


def _check_finite(**vals: float) -> None:
    for k, v in vals.items():
        if not math.isfinite(v):
            raise ValueError(f"{k} must be finite")


def _raise(exc: BaseException) -> None:
    raise exc


class JobHandle:
    """Handle on a running job: progress, wait, cancel."""

    def __init__(self, cancel: Callable[[], None], total: int | None) -> None:
        self._cancel = cancel
        self._total = total
        self._acked = 0
        self._done = threading.Event()
        self.ok: bool | None = None
        self.reason: str = ""

    def progress(self) -> tuple[int, int | None]:
        return (self._acked, self._total)

    def wait(self, timeout: float | None = None) -> bool:
        return self._done.wait(timeout)

    def cancel(self) -> None:
        self._cancel()


class _Job:
    def __init__(
        self,
        stream: Iterator[tuple[int, str]],
        total: int | None,
        kind: Literal["job", "frame"],
        cancel: Callable[[], None],
        est_seconds: float | None,
    ) -> None:
        self.it = stream
        self.peeked: tuple[int, str] | None = None
        self.exhausted = False
        self.draining = False
        self.finished = False
        self.kind = kind
        self.handle = JobHandle(cancel, total)
        self.fut: Future[None] = Future()
        self.est = est_seconds or 0.0
        self.drain_at = 0.0
        self.warned = False
        self.acked = 0


@dataclass(slots=True)
class _Tag:
    job: _Job | None = None
    src: int | None = None
    cb: Callable[[Ok | Error], None] | None = None
    fut: Future[Any] | None = None


@dataclass(slots=True)
class _IdleWaiter:
    resolve: Callable[[], None]
    cancel: Callable[[], None]


class _SyncTimeoutError(Exception):
    pass


_M_WORD = re.compile(r"M0*(\d+)", re.IGNORECASE)


class Controller:
    def __init__(
        self,
        transport_factory: Callable[[], Transport],
        on_event: Callable[[ControllerEvent], None],
        status_hz: float = 5.0,
        clock: Callable[[], float] = time.monotonic,
        *,
        profile: MachineProfile | None = None,
    ) -> None:
        if status_hz <= 0:
            raise ValueError("status_hz must be > 0")
        self._factory = transport_factory
        self._on_event = on_event
        self._poll_period = 1.0 / status_hz
        self._clock = clock
        self._profile = profile
        self._lock = threading.RLock()
        self._state = ControllerState.DISCONNECTED
        self._ack = False
        self._transport: Transport | None = None
        self._thread: threading.Thread | None = None
        self._cmds: queue.SimpleQueue[Callable[[], None]] = queue.SimpleQueue()
        self._connect_done = threading.Event()
        self._connect_error: ConnectError | None = None
        self._connecting = False
        self._alive = False
        self._live: set[Future[Any]] = set()
        self._reset_session()

    # ---- session bookkeeping -----------------------------------------------------------

    def _reset_session(self) -> None:
        rx = self._profile.rx_buffer if self._profile else 128
        mode = self._profile.streaming if self._profile else "char_count"
        self._streamer = Streamer(rx, mode)
        self._settings: dict[int, str] = {}
        self._last_status: StatusReport | None = None
        self._last_status_at = 0.0
        self._last_poll = 0.0
        self._stall_warned = False
        self._job: _Job | None = None
        self._job_reserved = False
        self._opq: deque[tuple[str, _Tag]] = deque()
        self._waiters: list[_IdleWaiter] = []
        self._write_blocked = False
        self._closing = False
        self._close_reason = "closed"
        self._error_exit = False
        self._pending_alarm: int | None = None
        self._m3_active = False
        self._spindle_stop_sent = False
        self._resumed_at = 0.0
        self._fire_deadline: float | None = None
        self._fire_active = False
        self._handshaking = False

    # ---- public properties -----------------------------------------------------------------

    @property
    def state(self) -> ControllerState:
        return self._state

    @property
    def transport(self) -> Transport | None:
        """The open transport (the Virtual A5 reaches the in-process fake through it)."""
        return self._transport

    @property
    def last_status(self) -> StatusReport | None:
        return self._last_status

    @property
    def safety_ack(self) -> bool:
        return self._ack

    def set_safety_ack(self, value: bool) -> None:
        """Set the safety ack that ``fire``, ``frame`` and ``run_job`` require.

        It lasts until a job ends (however it ends) or the connection closes.
        """
        self._ack = bool(value)

    def settings(self) -> Mapping[int, str]:
        with self._lock:
            return MappingProxyType(dict(self._settings))

    # ---- connect / disconnect ---------------------------------------------------------------

    def connect(self) -> None:
        with self._lock:
            if self._connecting or self._state not in (
                ControllerState.DISCONNECTED,
                ControllerState.ERROR,
            ):
                raise BusyError("already connected or connecting")
            self._connecting = True
            self._reset_session()
            self._cmds = queue.SimpleQueue()
            self._connect_done.clear()
            self._connect_error = None
            self._alive = True
            self._state = ControllerState.DISCONNECTED
            th = threading.Thread(target=self._thread_main, name="kerf-grbl-io", daemon=True)
            self._thread = th
        th.start()
        limit = BANNER_TIMEOUT_S + 3 * HANDSHAKE_TIMEOUT_S + 5.0
        if not self._connect_done.wait(limit):
            self._closing = True
            th.join(2.0)
            raise ConnectError("timed out while connecting")
        err = self._take_connect_error()
        if err is not None:
            th.join(JOIN_TIMEOUT_S)
            raise err

    def _take_connect_error(self) -> ConnectError | None:
        return self._connect_error

    def disconnect(self) -> None:
        th = self._thread
        if th is None or not th.is_alive():
            return
        hold = not self._idle_for_stop()
        if hold:
            self._rt(RT.HOLD)
        self._cmds.put(lambda: self._cmd_disconnect(hold))
        if threading.current_thread() is not th:
            th.join(JOIN_TIMEOUT_S)

    # ---- public commands --------------------------------------------------------------------

    def send_command(self, line: str) -> Future[GrblMsg]:
        self._require_idle_connected()
        verdict = console_filter(line, self._state, self._ack)
        if isinstance(verdict, Blocked):
            raise ConsoleBlockedError(verdict.reason)
        text = strip_gcode_line(line)
        self._check_line(text)
        fut: Future[GrblMsg] = Future()

        def start() -> None:
            self._queue_line(text, _Tag(cb=lambda m: _resolve(fut, m), fut=fut), announce=True)

        self._submit(start, fut)
        return fut

    def refresh_settings(self) -> Future[Mapping[int, str]]:
        self._require_idle_connected()
        fut: Future[Mapping[int, str]] = Future()

        def start() -> None:
            def cb(msg: Ok | Error) -> None:
                if isinstance(msg, Ok):
                    _resolve(fut, self.settings())
                else:
                    _fail(fut, GrblCommandError(msg.code, describe_error(msg.code)))

            self._queue_line("$$", _Tag(cb=cb, fut=fut), announce=True)

        self._submit(start, fut)
        return fut

    def home(self) -> Future[None]:
        if (self._profile is not None and not self._profile.has_homing) or self._settings.get(
            22
        ) == "0":
            raise CapabilityError("homing is not available (profile or $22=0)")
        self._require_connected()
        if self._is_busy():
            raise BusyError("controller is busy")
        return self._op("$H", wait_idle=True)

    def unlock(self) -> Future[None]:
        self._require_idle_connected()

        def on_ok() -> None:
            if self._state is ControllerState.ALARM:
                self._set_state(ControllerState.READY)

        return self._op("$X", wait_idle=False, on_ok=on_ok)

    def set_work_origin(self) -> Future[None]:
        self._require_ready()
        return self._op("G10 L20 P1 X0 Y0", wait_idle=False)

    def go_to(self, x: float, y: float, feed: float) -> Future[None]:
        _check_finite(x=x, y=y, feed=feed)
        if feed <= 0:
            raise ValueError("feed must be > 0")
        self._require_ready()
        return self._op(f"$J=G90 G21 X{_fmt(x)} Y{_fmt(y)} F{_fmt(feed)}", wait_idle=True)

    def jog(self, dx: float, dy: float, feed: float) -> None:
        """Relative jog; silently ignored unless the controller is READY."""
        _check_finite(dx=dx, dy=dy, feed=feed)
        if feed <= 0:
            raise ValueError("feed must be > 0")
        if self._state is not ControllerState.READY or self._is_busy():
            return
        line = f"$J=G91 G21 X{_fmt(dx)} Y{_fmt(dy)} F{_fmt(feed)}"
        with contextlib.suppress(BusyError):
            self._submit(lambda: self._queue_line(line, _Tag(), announce=True))

    def jog_cancel(self) -> None:
        if self._thread is not None and self._thread.is_alive():
            self._rt(RT.JOG_CANCEL)

    def fire(self, power_pct: float, duration_s: float) -> None:
        """Fire the laser (constant power) for a short, clamped time. Needs the safety ack."""
        _check_finite(power_pct=power_pct, duration_s=duration_s)
        if not self._ack:
            raise SafetyAckRequired("fire requires the session safety acknowledgement")
        if power_pct <= 0 or duration_s <= 0:
            raise ValueError("power and duration must be > 0")
        self._require_ready()
        cap_pct = self._profile.fire_max_pct if self._profile else DEFAULT_FIRE_MAX_PCT
        cap_s = self._profile.fire_max_s if self._profile else DEFAULT_FIRE_MAX_S
        if cap_pct <= 0:
            raise CapabilityError("this machine profile does not allow test fire")
        pct = min(power_pct, cap_pct)
        dur = min(duration_s, cap_s)
        s_val = max(1, round(pct / 100.0 * self._s_max()))
        self._fire_active = True

        def start() -> None:
            def cb(msg: Ok | Error) -> None:
                if isinstance(msg, Ok):
                    self._fire_deadline = self._clock() + dur
                else:
                    self._fire_active = False

            self._queue_line(f"M3 S{s_val}", _Tag(cb=cb), announce=True)

        try:
            self._submit(start)
        except BusyError:
            self._fire_active = False
            raise

    def fire_off(self) -> None:
        """Turn the test fire off now (hold-to-fire release)."""
        with contextlib.suppress(BusyError):
            self._submit(self._fire_off)

    def frame(self, rect: Rect, power_pct: float, feed: float) -> Future[None]:
        """Trace the rectangle; power is clamped to the profile's frame_power_pct (default 0)."""
        _check_finite(power_pct=power_pct, feed=feed)
        if not self._ack:
            raise SafetyAckRequired("frame requires the session safety acknowledgement")
        if feed <= 0:
            raise ValueError("feed must be > 0")
        self._require_ready()
        cap = self._profile.frame_power_pct if self._profile else 0.0
        pct = min(max(power_pct, 0.0), cap)
        s_val = round(pct / 100.0 * self._s_max())
        x0, y0, x1, y1 = (_fmt(v) for v in (rect.x0, rect.y0, rect.x1, rect.y1))
        f = _fmt(feed)
        lines = ["G90 G21", f"G0 X{x0} Y{y0}"]
        if s_val > 0:
            lines.append(f"M4 S{s_val}")
        lines += [
            f"G1 X{x1} Y{y0} F{f} S{s_val}",
            f"G1 X{x1} Y{y1}",
            f"G1 X{x0} Y{y1}",
            f"G1 X{x0} Y{y0}",
            "M5 S0",
        ]
        job = self._start_job(lines, len(lines), "frame", None)
        return job.fut

    def run_job(
        self,
        lines: Iterable[str],
        total: int | None = None,
        *,
        est_seconds: float | None = None,
    ) -> JobHandle:
        """Stream G-code. Needs the safety ack (owner decision: defence in depth behind JobService).

        Raises ``SafetyAckRequired`` without it, and ``ValueError`` if a line cannot fit the
        buffer; either way nothing is sent.
        """
        if not self._ack:
            raise SafetyAckRequired("run_job requires the session safety acknowledgement")
        return self._start_job(lines, total, "job", est_seconds).handle

    def pause(self) -> None:
        if self._state is not ControllerState.RUNNING:
            return
        self._rt(RT.HOLD)
        self._cmds.put(self._enter_hold)

    def resume(self) -> None:
        if self._state is not ControllerState.PAUSED:
            return
        self._rt(RT.RESUME)
        self._cmds.put(self._after_resume)

    def stop(self) -> None:
        """Safe-stop sequence (A5). Never blocks: the hold byte goes out on the caller thread."""
        if self._state in (ControllerState.DISCONNECTED, ControllerState.CONNECTING):
            return
        hold = not self._idle_for_stop()
        if hold:
            self._rt(RT.HOLD)
        self._cmds.put(lambda: self._cmd_stop(hold))

    # ---- caller-side helpers --------------------------------------------------------------

    def _is_busy(self) -> bool:
        return (
            self._state in (ControllerState.RUNNING, ControllerState.PAUSED) or self._job_reserved
        )

    def _require_connected(self) -> None:
        if self._state in (
            ControllerState.DISCONNECTED,
            ControllerState.CONNECTING,
            ControllerState.ERROR,
        ):
            raise BusyError("not connected")

    def _require_idle_connected(self) -> None:
        self._require_connected()
        if self._is_busy():
            raise BusyError("controller is busy running a job")

    def _require_ready(self) -> None:
        self._require_connected()
        if self._state is not ControllerState.READY or self._is_busy() or self._fire_active:
            raise BusyError(f"controller is not ready (state {self._state.value})")

    def _check_line(self, text: str) -> None:
        try:
            text.encode("ascii")
        except UnicodeEncodeError as exc:
            raise ValueError("line contains non-ASCII characters") from exc
        if len(text) + 1 > self._streamer.usable:
            raise ValueError(f"line longer than the GRBL buffer ({self._streamer.usable} bytes)")

    def _s_max(self) -> int:
        try:
            v = int(float(self._settings.get(30, "")))
        except ValueError:
            v = 0
        if v > 0:
            return v
        return self._profile.s_max if self._profile else DEFAULT_S_MAX

    def _idle_for_stop(self) -> bool:
        st = self._last_status
        return (
            self._job is None
            and not self._job_reserved
            and self._state is ControllerState.READY
            and st is not None
            and st.state is MachineState.IDLE
        )

    def _submit(self, fn: Callable[[], None], *futs: Future[Any]) -> None:
        with self._lock:
            if not self._alive:
                raise BusyError("not connected")
            for f in futs:
                self._live.add(f)
                f.add_done_callback(self._forget)
            self._cmds.put(fn)

    def _forget(self, fut: Future[Any]) -> None:
        with self._lock:
            self._live.discard(fut)

    def _op(
        self, line: str, *, wait_idle: bool, on_ok: Callable[[], None] | None = None
    ) -> Future[None]:
        fut: Future[None] = Future()

        def start() -> None:
            def cb(msg: Ok | Error) -> None:
                if isinstance(msg, Ok):
                    if on_ok is not None:
                        on_ok()
                    if wait_idle:
                        self._arm_idle(lambda: _resolve(fut, None), fut.cancel)
                    else:
                        _resolve(fut, None)
                else:
                    _fail(fut, GrblCommandError(msg.code, describe_error(msg.code)))

            self._queue_line(line, _Tag(cb=cb, fut=fut), announce=True)

        self._submit(start, fut)
        return fut

    def _start_job(
        self,
        lines: Iterable[str],
        total: int | None,
        kind: Literal["job", "frame"],
        est: float | None,
    ) -> _Job:
        stream: Iterator[tuple[int, str]]
        if isinstance(lines, Sequence) and not isinstance(lines, str):
            stripped = list(iter_stream_lines(lines))
            for _, text in stripped:
                self._check_line(text)
            if total is None:
                total = len(stripped)
            stream = iter(stripped)
        else:
            stream = iter_stream_lines(lines)
        job = _Job(stream, total, kind, self.stop, est)
        with self._lock:
            self._require_ready()
            self._job_reserved = True
        try:
            self._submit(lambda: self._begin_job(job), job.fut)
        except BusyError:
            self._job_reserved = False
            raise
        return job

    # ---- realtime -------------------------------------------------------------------------

    def _rt(self, byte: RT, *, force: bool = False) -> None:
        """Write one realtime byte from any thread; never takes the line-write path."""
        t = self._transport
        if t is None or (self._write_blocked and not force):
            return
        try:
            t.write_realtime(byte.value)
        except TransportClosed as exc:
            if threading.current_thread() is self._thread:
                raise
            self._cmds.put(functools.partial(_raise, exc))

    # ---- I/O thread ----------------------------------------------------------------------

    def _emit(self, ev: ControllerEvent) -> None:
        try:
            self._on_event(ev)
        except Exception:
            log.exception("on_event callback raised for %s", type(ev).__name__)

    def _set_state(self, new: ControllerState) -> None:
        with self._lock:
            old = self._state
            if old is new:
                return
            self._state = new
        self._emit(StateChanged(old, new))

    def _thread_main(self) -> None:
        reason = "closed"
        try:
            try:
                self._open()
                self._handshake()
            except (_SyncTimeoutError, ConnectError) as exc:
                self._connect_error = (
                    exc if isinstance(exc, ConnectError) else ConnectError(str(exc))
                )
                reason = f"connect failed: {exc}"
            except TransportClosed as exc:
                self._connect_error = ConnectError(f"connection failed: {exc}")
                reason = f"connect failed: {exc}"
            else:
                self._connect_done.set()
                self._loop()
                reason = self._close_reason
        except TransportClosed as exc:
            reason = f"transport closed: {exc}"
        except Exception as exc:
            log.exception("controller thread failed; running safe stop")
            reason = f"internal error: {exc}"
            self._emergency(reason)
        finally:
            self._teardown(reason)
            self._connect_done.set()

    def _open(self) -> None:
        self._set_state(ControllerState.CONNECTING)
        t = self._factory()
        self._transport = t
        t.open()

    def _emergency(self, reason: str) -> None:
        self._error_exit = True
        try:
            self._safe_stop(False)
        except Exception:
            log.exception("safe stop failed during emergency; sending raw hold and reset")
            for b in (RT.HOLD, RT.RESET):
                with contextlib.suppress(Exception):
                    self._rt(b, force=True)
        job = self._job
        if job is not None:
            self._finish_job(job, False, reason, set_state=False)

    def _teardown(self, reason: str) -> None:
        with self._lock:
            self._alive = False
            self._connecting = False
            live = list(self._live)
        t = self._transport
        if t is not None:
            with contextlib.suppress(Exception):
                t.close()
        job = self._job
        if job is not None:
            self._finish_job(job, False, "disconnected", set_state=False)
        self._drop_pending()
        for f in live:
            f.cancel()
        self._fire_deadline = None
        self._fire_active = False
        self._ack = False  # a new connection needs a new ack
        final = ControllerState.ERROR if self._error_exit else ControllerState.DISCONNECTED
        self._set_state(final)
        self._emit(Disconnected(reason))

    # -- handshake

    def _handshake(self) -> None:
        self._handshaking = True
        try:
            if self._wait_banner(BANNER_TIMEOUT_S):
                self._run_sync("$$")
                msgs = self._run_sync("$I")
            else:
                # A23: nudge the board, then ask for build info; any answer means proceed.
                self._streamer.on_sent("\r", None, _Tag())
                self._write_raw(b"\r\n")
                msgs = self._run_sync("$I")
                self._run_sync("$$")
            self._configure_streamer(msgs)
            self._rt(RT.STATUS)
            report = self._wait_status(HANDSHAKE_TIMEOUT_S)
        finally:
            self._handshaking = False
        self._last_status_at = time.monotonic()
        alarm = report is not None and report.state is MachineState.ALARM
        self._set_state(ControllerState.ALARM if alarm else ControllerState.READY)

    def _configure_streamer(self, msgs: list[GrblMsg]) -> None:
        rx = self._streamer.rx_buffer
        for m in msgs:
            if isinstance(m, Bracket) and m.kind == "OPT":
                parts = m.body.split(",")
                if len(parts) >= 3 and parts[2].strip().isdigit():
                    rx = min(rx, int(parts[2]))
        if rx != self._streamer.rx_buffer and self._streamer.pending == 0:
            self._streamer = Streamer(rx, self._streamer.mode)

    def _wait_banner(self, timeout: float) -> bool:
        end = time.monotonic() + timeout
        while time.monotonic() < end:
            raw = self._read(READ_SLICE_S)
            if raw is None:
                continue
            if isinstance(self._dispatch(raw), Welcome):
                return True
        return False

    def _wait_status(self, timeout: float) -> StatusReport | None:
        end = time.monotonic() + timeout
        while time.monotonic() < end:
            raw = self._read(READ_SLICE_S)
            if raw is None:
                continue
            msg = self._dispatch(raw)
            if isinstance(msg, Status):
                return msg.report
        return None

    def _run_sync(self, line: str, timeout: float | None = None) -> list[GrblMsg]:
        """Send one line and process messages until its ok/error arrives (I/O thread only)."""
        box: list[Ok | Error] = []
        self._send_line(line, _Tag(cb=box.append), announce=True)
        end = time.monotonic() + (HANDSHAKE_TIMEOUT_S if timeout is None else timeout)
        msgs: list[GrblMsg] = []
        while not box:
            if time.monotonic() > end:
                raise _SyncTimeoutError(f"no response to {line!r}")
            raw = self._read(READ_SLICE_S)
            if raw is not None:
                msgs.append(self._dispatch(raw))
        return msgs

    # -- main loop

    def _loop(self) -> None:
        while not self._closing:
            self._drain_commands()
            if self._is_closing():
                break
            self._check_timers()
            self._pump()
            self._maybe_poll()
            raw = self._read(READ_SLICE_S)
            if raw is not None:
                self._dispatch(raw)
            self._check_stall()

    def _is_closing(self) -> bool:
        return self._closing

    def _drain_commands(self) -> None:
        while True:
            try:
                fn = self._cmds.get_nowait()
            except queue.Empty:
                return
            fn()

    def _read(self, timeout: float) -> str | None:
        t = self._transport
        if t is None:
            raise TransportClosed("no transport")
        return t.readline(timeout)

    def _write_raw(self, data: bytes) -> None:
        t = self._transport
        if t is None:
            raise TransportClosed("no transport")
        t.write(data)

    def _send_line(self, text: str, tag: _Tag, *, announce: bool = False) -> None:
        data = (text + "\n").encode("ascii")
        self._write_raw(data)
        self._streamer.on_sent(text, tag.src, tag)
        if announce:
            self._emit(ConsoleLine("tx", text))

    def _queue_line(self, text: str, tag: _Tag, *, announce: bool = False) -> None:
        self._opq.append((text, tag))
        if announce:
            self._emit(ConsoleLine("tx", text))

    def _maybe_poll(self) -> None:
        now = time.monotonic()
        if now - self._last_poll >= self._poll_period:
            self._last_poll = now
            self._rt(RT.STATUS)

    def _check_stall(self) -> None:
        if not self._stall_warned and time.monotonic() - self._last_status_at > STATUS_TIMEOUT_S:
            self._stall_warned = True
            self._emit(
                ConsoleLine("warn", "status poll timed out; the controller is not answering")
            )

    def _check_timers(self) -> None:
        dl = self._fire_deadline
        if dl is not None and self._clock() >= dl:
            self._fire_off()
        job = self._job
        if (
            job is not None
            and job.draining
            and not job.warned
            and self._clock() - job.drain_at > job.est + COMPLETION_SLACK_S
        ):
            job.warned = True
            self._emit(ConsoleLine("warn", "job is taking longer than estimated to finish"))

    def _fire_off(self) -> None:
        self._fire_deadline = None
        self._fire_active = False
        self._queue_line("M5 S0", _Tag(), announce=True)

    # -- streaming

    def _pump(self) -> None:
        if self._write_blocked:
            return
        st = self._streamer
        while self._opq:
            text, tag = self._opq[0]
            if not st.can_send(text):
                return
            self._opq.popleft()
            self._send_line(text, tag)
        job = self._job
        if (
            job is None
            or job.finished
            or job.draining
            or self._state is not ControllerState.RUNNING
        ):
            return
        while True:
            if job.peeked is None:
                job.peeked = next(job.it, None)
                if job.peeked is None:
                    job.exhausted = True
                    break
            src, text = job.peeked
            try:
                text.encode("ascii")
                fits = st.can_send(text)
            except ValueError as exc:
                self._stop_current(f"line {src + 1} cannot be sent: {exc}")
                return
            if not fits:
                break
            job.peeked = None
            self._send_line(text, _Tag(job=job, src=src))
            if "M" in text or "m" in text:
                self._track_spindle(text)
        if job.exhausted and st.pending == 0 and not job.draining:
            job.draining = True
            job.drain_at = self._clock()
            self._arm_idle(
                lambda: self._finish_job(job, True, "completed"),
                lambda: None,
            )

    def _track_spindle(self, text: str) -> None:
        for m in _M_WORD.findall(text):
            v = int(m)
            if v == 3:
                self._m3_active = True
            elif v in (2, 4, 5, 30):
                self._m3_active = False

    def _begin_job(self, job: _Job) -> None:
        if self._state is not ControllerState.READY or self._job is not None:
            self._finish_job(job, False, "controller not ready", set_state=False)
            return
        self._job = job
        self._m3_active = False
        self._spindle_stop_sent = False
        self._set_state(ControllerState.RUNNING)

    def _finish_job(self, job: _Job, ok: bool, reason: str, *, set_state: bool = True) -> None:
        if job.finished:
            return
        job.finished = True
        if self._job is job:
            self._job = None
        with self._lock:
            self._job_reserved = False
        if job.kind == "job":
            # Owner decision: every burn needs a fresh ack, so a job uses it up however it
            # ends. Cleared before any event, so listeners never see a stale ack.
            self._ack = False
        if set_state and self._state in (ControllerState.RUNNING, ControllerState.PAUSED):
            self._set_state(ControllerState.READY)
        if job.kind == "job":
            self._emit(JobFinished(ok, reason))
        elif ok:
            _resolve(job.fut, None)
        else:
            _fail(job.fut, KerfError(f"frame failed: {reason}"))
        job.handle.ok = ok
        job.handle.reason = reason
        job.handle._done.set()

    # -- idle waiters

    def _arm_idle(self, resolve: Callable[[], None], cancel: Callable[[], Any]) -> None:
        self._waiters.append(_IdleWaiter(resolve, lambda: cancel()))
        self._request_status()

    def _request_status(self) -> None:
        self._last_poll = time.monotonic()
        self._rt(RT.STATUS)

    def _cancel_waiters(self) -> None:
        ws, self._waiters = self._waiters, []
        for w in ws:
            w.cancel()

    # -- message handling

    def _dispatch(self, raw: str) -> GrblMsg:
        msg = parse_line(raw)
        if isinstance(msg, Status):
            self._on_status(msg.report)
        elif isinstance(msg, (Ok, Error)):
            self._on_ack(msg)
        elif isinstance(msg, Alarm):
            self._emit(ConsoleLine("rx", raw))
            self._enter_alarm(msg.code)
        elif isinstance(msg, Welcome):
            self._emit(ConsoleLine("rx", raw))
            if not self._handshaking:
                self._on_unexpected_reset()
        elif isinstance(msg, Setting):
            self._settings[msg.n] = msg.value
            self._emit(ConsoleLine("rx", raw))
        elif isinstance(msg, Unknown):
            self._emit(ConsoleLine("rx", raw))
            self._on_unknown(raw)
        else:
            self._emit(ConsoleLine("rx", raw))
        return msg

    def _on_ack(self, msg: Ok | Error) -> None:
        try:
            self._streamer.on_ack(msg)
        except StreamerDesync as exc:
            self._emit(ConsoleLine("warn", f"desync: {exc}"))
            self._stop_current(f"desync: {exc}")
            return
        tag: _Tag | None = self._streamer.last_tag
        if tag is None:
            return
        job = tag.job
        if job is not None:
            if job.finished:
                return
            if isinstance(msg, Ok):
                job.acked += 1
                job.handle._acked = job.acked
                assert tag.src is not None
                self._emit(LineAcked(tag.src))
            else:
                text = describe_error(msg.code)
                self._emit(GrblErrorEvent(tag.src, msg.code, text))
                self._stop_current(f"error:{msg.code}: {text}")
            return
        if isinstance(msg, Error):
            text = describe_error(msg.code)
            self._emit(ConsoleLine("rx", f"error:{msg.code}"))
            if tag.cb is None:
                self._emit(GrblErrorEvent(None, msg.code, text))
        else:
            self._emit(ConsoleLine("rx", "ok"))
        if tag.cb is not None:
            tag.cb(msg)

    def _on_unknown(self, raw: str) -> None:
        job = self._job
        if (
            job is not None
            and not job.finished
            and self._streamer.pending > 0
            and not self._handshaking
        ):
            self._emit(ConsoleLine("warn", f"garbled response during job: {raw[:40]!r}"))
            self._stop_current(f"desync: unparseable response {raw[:40]!r}")

    def _on_status(self, report: StatusReport) -> None:
        self._last_status = report
        self._last_status_at = time.monotonic()
        self._stall_warned = False
        if self._handshaking or self._state is ControllerState.CONNECTING:
            return
        self._emit(StatusUpdated(report))
        s = report.state
        state = self._state
        if s is MachineState.ALARM:
            if state is not ControllerState.ALARM:
                self._enter_alarm(None)
        elif s is MachineState.IDLE:
            if state is ControllerState.ALARM and self._job is None:
                self._set_state(ControllerState.READY)
        elif s in (MachineState.HOLD, MachineState.DOOR):
            if state is ControllerState.RUNNING and (
                s is MachineState.DOOR or time.monotonic() - self._resumed_at > 0.5
            ):
                self._enter_hold()
            elif (
                self._state is ControllerState.PAUSED
                and self._m3_active
                and not self._spindle_stop_sent
            ):
                self._spindle_stop_sent = True
                self._rt(RT.SPINDLE_STOP)
        if s is MachineState.IDLE and self._waiters and self._streamer.pending == 0:
            ws, self._waiters = self._waiters, []
            for w in ws:
                w.resolve()

    def _enter_hold(self) -> None:
        if self._state is not ControllerState.RUNNING:
            return
        self._spindle_stop_sent = False
        self._set_state(ControllerState.PAUSED)
        self._request_status()

    def _after_resume(self) -> None:
        if self._state is not ControllerState.PAUSED:
            return
        self._resumed_at = time.monotonic()
        self._spindle_stop_sent = False
        self._set_state(ControllerState.RUNNING)
        self._request_status()

    def _enter_alarm(self, code: int | None) -> None:
        if code is not None:
            self._emit(AlarmEvent(code, describe_alarm(code)))
        if self._handshaking or self._state is ControllerState.CONNECTING:
            return
        self._fire_deadline = None
        self._fire_active = False
        job = self._job
        if job is not None:
            self._finish_job(
                job, False, f"alarm:{code}" if code is not None else "alarm", set_state=False
            )
        self._cancel_waiters()
        self._set_state(ControllerState.ALARM)

    def _on_unexpected_reset(self) -> None:
        """A welcome banner outside a handshake or our own reset: the board was reset."""
        self._drop_pending()
        self._fire_deadline = None
        self._fire_active = False
        self._opq.clear()
        job = self._job
        if job is not None:
            self._finish_job(job, False, "controller reset", set_state=False)
        if self._state in (ControllerState.RUNNING, ControllerState.PAUSED):
            self._set_state(ControllerState.READY)
        self._request_status()

    def _drop_pending(self) -> None:
        for tag in self._streamer.drain():
            if isinstance(tag, _Tag) and tag.fut is not None:
                tag.fut.cancel()
        while self._opq:
            _, tag = self._opq.popleft()
            if tag.fut is not None:
                tag.fut.cancel()
        self._cancel_waiters()

    # -- stop / disconnect

    def _stop_current(self, reason: str, hold_sent: bool = False) -> None:
        job = self._job
        self._safe_stop(hold_sent)
        if job is not None:
            self._finish_job(job, False, reason, set_state=False)
        self._after_reset()

    def _after_reset(self) -> None:
        code, self._pending_alarm = self._pending_alarm, None
        if code is not None:
            self._emit(AlarmEvent(code, describe_alarm(code)))
            self._set_state(ControllerState.ALARM)
        elif self._state in (ControllerState.RUNNING, ControllerState.PAUSED):
            self._set_state(ControllerState.READY)
        self._request_status()

    def _cmd_stop(self, hold_sent: bool) -> None:
        if self._closing:
            return
        if self._idle_for_stop():
            self._fire_deadline = None
            self._fire_active = False
            self._queue_line("M5 S0", _Tag(), announce=True)
            return
        self._stop_current("stopped", hold_sent)

    def _cmd_disconnect(self, hold_sent: bool) -> None:
        self._close_reason = "user"
        if self._idle_for_stop():
            self._fire_deadline = None
            self._fire_active = False
            with contextlib.suppress(_SyncTimeoutError):
                self._run_sync("M5 S0", 1.0)
        else:
            with contextlib.suppress(TransportClosed):
                self._safe_stop(hold_sent)
        self._closing = True

    def _safe_stop(self, hold_sent: bool) -> None:
        """A5: ``!``, poll for Hold:0/Idle (2 s), ``^X``, discard in flight, wait for banner."""
        self._fire_deadline = None
        self._fire_active = False
        if not hold_sent:
            self._rt(RT.HOLD, force=True)
        end = time.monotonic() + HOLD_TIMEOUT_S
        held = False
        while not held and time.monotonic() < end:
            self._rt(RT.STATUS, force=True)
            slice_end = min(end, time.monotonic() + 0.1)
            while time.monotonic() < slice_end:
                raw = self._read(READ_SLICE_S)
                if raw is None:
                    continue
                msg = parse_line(raw)
                if isinstance(msg, Status):
                    rep = msg.report
                    if rep.state in (MachineState.IDLE, MachineState.ALARM) or (
                        rep.state is MachineState.HOLD and rep.substate in (0, None)
                    ):
                        held = True
                        break
                elif isinstance(msg, Alarm):
                    self._pending_alarm = msg.code
        self._write_blocked = True
        try:
            self._rt(RT.RESET, force=True)
            self._drop_pending()
            self._m3_active = False
            end = time.monotonic() + RESET_BANNER_TIMEOUT_S
            while True:
                if time.monotonic() > end:
                    raise TransportClosed("no welcome banner after reset")
                raw = self._read(READ_SLICE_S)
                if raw is None:
                    continue
                msg = parse_line(raw)
                if isinstance(msg, Welcome):
                    break
                if isinstance(msg, Alarm):
                    self._pending_alarm = msg.code
        finally:
            self._write_blocked = False
        self._last_status_at = time.monotonic()
