"""Controller events to Qt signals, and background calls for blocking work.

The controller's I/O thread calls :meth:`ControllerBridge.post`. That only takes a lock, files
the event and emits one queued wake-up signal; it never touches a widget. The wake-up slot runs
on the GUI thread and delivers at most ``1 / min_interval_s`` batches a second (A15):
``StatusUpdated`` and ``LineAcked`` are coalesced to the newest value, console lines go out as
one list, every other event is delivered in order.

:class:`BackgroundCalls` runs blocking calls (connect, planning, preflight, emit) on a worker
thread and hands the result back on the GUI thread, so the UI thread never waits on them.
"""

from __future__ import annotations

import itertools
import sys
import threading
import time
from collections import deque
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from typing import Any

from PySide6.QtCore import QObject, Qt, QTimer, Signal

from kerf.grbl.controller import (
    AlarmEvent,
    ConsoleLine,
    ControllerEvent,
    Disconnected,
    GrblErrorEvent,
    JobFinished,
    LineAcked,
    StateChanged,
    StatusUpdated,
)
from kerf.grbl.protocol import StatusReport

MIN_INTERVAL_S = 0.05  # 20 Hz delivery (A15)
MAX_PENDING = 50_000  # console lines beyond this between two deliveries are dropped


GIL_SWITCH_INTERVAL_S = 0.0005


def tune_gil() -> None:
    """Let the GUI thread win the GIL back within 0.5 ms while the I/O thread streams.

    With CPython's default 5 ms interval, each Python call the event loop makes can wait a full
    interval behind a busy streaming thread; a 50k-line job then stalls the UI for 100+ ms
    (measured by UI-04). Only ever lowers the interval.
    """
    if sys.getswitchinterval() > GIL_SWITCH_INTERVAL_S:
        sys.setswitchinterval(GIL_SWITCH_INTERVAL_S)


class ControllerBridge(QObject):
    state_changed = Signal(object)  # ControllerState
    status = Signal(object)  # StatusReport, newest only
    progress = Signal(int)  # source index of the newest acknowledged line
    console_lines = Signal(list)  # list[ConsoleLine]
    alarm = Signal(object)  # AlarmEvent
    grbl_error = Signal(object)  # GrblErrorEvent
    job_finished = Signal(object)  # JobFinished
    disconnected = Signal(str)
    _wake = Signal()

    def __init__(self, parent: QObject | None = None, min_interval_s: float = MIN_INTERVAL_S):
        super().__init__(parent)
        tune_gil()
        self._min_interval = min_interval_s
        self._lock = threading.Lock()
        self._items: deque[ControllerEvent] = deque()
        self._console: deque[ConsoleLine] = deque()
        self._status: StatusReport | None = None
        self._ack: int | None = None
        self._pending = False
        self._last_flush = 0.0
        self._timer = QTimer(self)
        self._timer.setSingleShot(True)
        self._timer.timeout.connect(self._flush)
        self._wake.connect(self._on_wake, Qt.ConnectionType.QueuedConnection)

    # -- I/O thread side ---------------------------------------------------------------------
    def post(self, ev: ControllerEvent) -> None:
        """Called from the controller thread. Thread-safe; touches no widget."""
        with self._lock:
            if isinstance(ev, StatusUpdated):
                self._status = ev.report
            elif isinstance(ev, LineAcked):
                self._ack = ev.index
            elif isinstance(ev, ConsoleLine):
                # Console text has no ordering relation to the other events; keeping it apart
                # lets status and ack coalesce even while "ok" lines stream in.
                if len(self._console) < MAX_PENDING:
                    self._console.append(ev)
            else:
                self._file_coalesced()
                self._items.append(ev)
            wake = not self._pending
            self._pending = True
        if wake:
            self._wake.emit()

    def _file_coalesced(self) -> None:
        """Keep order: newest status/ack go in front of a discrete event that follows them."""
        if self._ack is not None:
            self._items.append(LineAcked(self._ack))
            self._ack = None
        if self._status is not None:
            self._items.append(StatusUpdated(self._status))
            self._status = None

    # -- GUI thread side ---------------------------------------------------------------------
    def _on_wake(self) -> None:
        wait = self._min_interval - (time.monotonic() - self._last_flush)
        if wait <= 0:
            self._flush()
        elif not self._timer.isActive():
            self._timer.start(max(1, round(wait * 1000)))

    def _flush(self) -> None:
        with self._lock:
            self._file_coalesced()
            items = list(self._items)
            self._items.clear()
            console = list(self._console)
            self._console.clear()
            self._pending = False
        self._last_flush = time.monotonic()
        for ev in items:
            if isinstance(ev, StatusUpdated):
                self.status.emit(ev.report)
            elif isinstance(ev, LineAcked):
                self.progress.emit(ev.index)
            elif isinstance(ev, StateChanged):
                self.state_changed.emit(ev.new)
            elif isinstance(ev, AlarmEvent):
                self.alarm.emit(ev)
            elif isinstance(ev, GrblErrorEvent):
                self.grbl_error.emit(ev)
            elif isinstance(ev, JobFinished):
                self.job_finished.emit(ev)
            elif isinstance(ev, Disconnected):
                self.disconnected.emit(ev.reason)
        if console:
            self.console_lines.emit(console)

    def flush_now(self) -> None:
        """Deliver everything pending immediately (GUI thread; used when closing and in tests)."""
        self._flush()


class BackgroundCalls(QObject):
    """Run ``fn()`` on a worker thread; call ``on_ok(result)`` or ``on_error(exc)`` on the GUI."""

    _done = Signal(int)

    def __init__(self, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self._pool = ThreadPoolExecutor(max_workers=2, thread_name_prefix="kerf-gui-bg")
        self._ids = itertools.count()
        self._lock = threading.Lock()
        self._results: dict[int, tuple[Any, BaseException | None]] = {}
        self._handlers: dict[int, tuple[Callable[[Any], None] | None, Callable[[Any], None] | None]]
        self._handlers = {}
        self.in_flight = 0
        self._done.connect(self._on_done, Qt.ConnectionType.QueuedConnection)

    def submit(
        self,
        fn: Callable[[], Any],
        on_ok: Callable[[Any], None] | None = None,
        on_error: Callable[[BaseException], None] | None = None,
    ) -> None:
        token = next(self._ids)
        self._handlers[token] = (on_ok, on_error)
        self.in_flight += 1

        def work() -> None:
            try:
                out: tuple[Any, BaseException | None] = (fn(), None)
            except BaseException as exc:
                out = (None, exc)
            with self._lock:
                self._results[token] = out
            self._done.emit(token)

        self._pool.submit(work)

    def _on_done(self, token: int) -> None:
        with self._lock:
            result, exc = self._results.pop(token)
        on_ok, on_error = self._handlers.pop(token)
        self.in_flight -= 1
        if exc is not None:
            if on_error is not None:
                on_error(exc)
        elif on_ok is not None:
            on_ok(result)

    def shutdown(self) -> None:
        self._pool.shutdown(wait=False, cancel_futures=True)
