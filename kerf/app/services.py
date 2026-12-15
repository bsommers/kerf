"""App services: machine sessions and JobService, the only path that starts a job.

Planning, emitting and preflight run inline on the caller's thread here. The CLI has no event
loop to protect; the GUI moves the same calls into a process pool (A14).
"""

from __future__ import annotations

import contextlib
import logging
import signal
import threading
import time
from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence
from concurrent.futures import Future
from dataclasses import dataclass, field
from types import MappingProxyType, TracebackType
from typing import Any, Literal, Protocol
from uuid import UUID

from kerf.app.context import AppContext
from kerf.core.assets import AssetStore
from kerf.core.document import Document, Layer, RotarySettings, Shape
from kerf.core.errors import (
    BusyError,
    CapabilityError,
    ConnectError,
    KerfError,
    SafetyAckRequired,
)
from kerf.core.geometry import Affine, Pt, Rect, translate
from kerf.core.machine import Fixture, MachineProfile
from kerf.grbl.controller import (
    AlarmEvent,
    ConsoleLine,
    Controller,
    ControllerEvent,
    ControllerState,
    JobHandle,
    StatusUpdated,
)
from kerf.grbl.protocol import MachineState, StatusReport
from kerf.grbl.transport import Transport
from kerf.plan.job import JobContext, JobPlan, apply_job_transforms, plan_job

log = logging.getLogger(__name__)

ORIGIN_NAMES: Mapping[str, Literal["absolute", "user_origin", "current_position"]] = (
    MappingProxyType(
        {
            "absolute": "absolute",
            "user": "user_origin",
            "user_origin": "user_origin",
            "current": "current_position",
            "current_position": "current_position",
        }
    )
)
DEFAULT_FRAME_FEED = 3000.0


# ------------------------------------------------------------------------------- errors


class UsageError(KerfError):
    """The command line is syntactically fine but incomplete or contradictory (exit 2)."""


class PreflightBlocked(KerfError):  # noqa: N818 - names fixed by the plan
    """Preflight returned block issues; nothing was sent (exit 3)."""

    def __init__(self, issues: Sequence[IssueLike]) -> None:
        self.issues = list(issues)
        detail = "; ".join(f"{i.code}: {i.message}" for i in self.issues)
        super().__init__(f"preflight blocked the job: {detail}")


class MachineFault(KerfError):  # noqa: N818 - names fixed by the plan
    """The machine alarmed, answered with an error, failed the job or disconnected (exit 4)."""


# ---------------------------------------------------------------- seams to Task 9 modules


class IssueLike(Protocol):
    @property
    def code(self) -> str: ...

    @property
    def severity(self) -> str: ...

    @property
    def message(self) -> str: ...


@dataclass(frozen=True, slots=True)
class LiveInfo:
    """Live machine facts handed to preflight (converted to ``LiveMachineFacts`` by default)."""

    settings: Mapping[int, str]
    state: MachineState
    wpos: Pt | None
    safety_ack: bool


PreflightFn = Callable[
    [JobPlan, Document, JobContext, MachineProfile, Fixture | None, LiveInfo],
    Sequence[IssueLike],
]
EmitFn = Callable[[JobPlan, int, str], Iterable[str]]


def default_preflight(
    plan: JobPlan,
    doc: Document,
    jctx: JobContext,
    machine: MachineProfile,
    fixture: Fixture | None,
    live: LiveInfo,
) -> Sequence[IssueLike]:
    from kerf.gcode.preflight import (
        LiveMachineFacts,
        PreflightIssue,
        preflight,
    )

    facts = LiveMachineFacts(
        settings=live.settings, state=live.state, wpos=live.wpos, safety_ack=live.safety_ack
    )
    out: list[IssueLike] = list(preflight(plan, doc, jctx, machine, fixture, facts))
    rot = doc.rotary
    if rot is not None and rot.enabled and not rot.calibrated:
        out.append(
            PreflightIssue(
                "ROTARY_UNCALIBRATED",
                "warn",
                "the rotary y-scale is not calibrated; sizes around the object may be off",
            )
        )
    return out


def default_emit(plan: JobPlan, s_max: int, air: str) -> Iterable[str]:
    from kerf.gcode.emit import EmitOptions, emit_gcode

    out: Iterable[str] = emit_gcode(plan, EmitOptions(s_max=s_max, air=air))  # type: ignore[arg-type,unused-ignore]
    return out


# --------------------------------------------------------------------- plan + transforms


@dataclass(frozen=True, slots=True)
class JobOptions:
    origin_mode: str | None = None  # absolute | user | current (None keeps the project's)
    anchor: str | None = None
    offset: Pt | None = None
    registration: Affine | None = None
    wpos: Pt | None = None  # work position to use instead of the live one (batch snapshot)


@dataclass(frozen=True, slots=True)
class PreparedJob:
    doc: Document
    plan: JobPlan
    jctx: JobContext
    issues: tuple[IssueLike, ...]
    live: LiveInfo


def apply_options(doc: Document, opts: JobOptions) -> Document:
    update: dict[str, Any] = {}
    if opts.origin_mode is not None:
        if opts.origin_mode not in ORIGIN_NAMES:
            raise UsageError(f"unknown origin mode {opts.origin_mode!r}")
        update["origin_mode"] = ORIGIN_NAMES[opts.origin_mode]
    if opts.anchor is not None:
        if opts.anchor not in {"tl", "tc", "tr", "ml", "mc", "mr", "bl", "bc", "br"}:
            raise UsageError(f"unknown anchor {opts.anchor!r}")
        update["anchor"] = opts.anchor
    if opts.registration is not None:
        update["registration"] = opts.registration
    if not update:
        return doc
    return doc.model_copy(update={"job": doc.job.model_copy(update=update)})


def plan_and_transform(
    doc: Document,
    assets: AssetStore,
    machine: MachineProfile,
    opts: JobOptions,
    wpos: Pt | None,
) -> tuple[Document, JobPlan, JobContext]:
    """Steps 1 and 2: plan the layers, then apply registration/origin, rotary and offset."""
    doc = apply_options(doc, opts)
    if doc.job.origin_mode == "current_position" and wpos is None:
        raise UsageError("origin 'current' needs the machine position (give --port)")
    plan = plan_job(doc, assets, machine)
    jctx = JobContext(doc.job.origin_mode, wpos, doc.rotary, machine)
    try:
        out = apply_job_transforms(plan, doc, jctx)
        if opts.offset is not None:
            shifted = doc.model_copy(
                update={
                    "job": doc.job.model_copy(
                        update={"registration": translate(opts.offset.x, opts.offset.y)}
                    )
                }
            )
            out = apply_job_transforms(out, shifted, JobContext("absolute", None, None, machine))
    except ValueError as exc:
        raise KerfError(str(exc)) from exc
    return doc, out, jctx


def offline_live(machine: MachineProfile) -> LiveInfo:
    """Facts for offline checks: the profile's probed settings (or its nominal ones), idle."""
    settings: Mapping[int, str] = machine.probed or {
        30: str(machine.s_max),
        32: "1",
        22: "1" if machine.has_homing else "0",
    }
    return LiveInfo(settings, MachineState.IDLE, None, True)


def check_offline(
    ctx: AppContext,
    doc: Document,
    assets: AssetStore,
    machine: MachineProfile,
    opts: JobOptions,
    preflight_fn: PreflightFn | None = None,
) -> PreparedJob:
    doc, plan, jctx = plan_and_transform(doc, assets, machine, opts, None)
    live = offline_live(machine)
    fn = preflight_fn or default_preflight
    issues = tuple(fn(plan, doc, jctx, machine, ctx.fixture(machine), live))
    return PreparedJob(doc, plan, jctx, issues, live)


def emit_lines(plan: JobPlan, machine: MachineProfile, emit_fn: EmitFn | None = None) -> list[str]:
    return list((emit_fn or default_emit)(plan, machine.s_max, machine.air))


# --------------------------------------------------------------------- machine session


class EventLog:
    """Thread-safe recorder of controller events."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self.alarm: AlarmEvent | None = None
        self.banner = ""
        self.build_info: list[str] = []
        self.console_errors: list[str] = []
        self.wco: Pt | None = None

    def __call__(self, ev: ControllerEvent) -> None:
        with self._lock:
            if isinstance(ev, StatusUpdated):
                if ev.report.wco is not None:
                    self.wco = ev.report.wco
            elif isinstance(ev, AlarmEvent):
                self.alarm = ev
            elif isinstance(ev, ConsoleLine) and ev.direction == "rx":
                if ev.text.startswith("Grbl"):
                    self.banner = ev.text
                elif ev.text.startswith(("[VER", "[OPT")):
                    self.build_info.append(ev.text)


def resolve_port(ctx: AppContext) -> str:
    port = ctx.options.port
    if port is None:
        raise UsageError("--port is required (a serial port, 'auto' or fake://...)")
    if port != "auto":
        return port
    ports = ctx.list_ports()
    if not ports:
        raise MachineFault("no serial ports found")
    return ports[0].device


class MachineSession:
    """Connects a Controller to a port and disconnects (laser off) on exit."""

    def __init__(
        self,
        ctx: AppContext,
        port: str,
        machine: MachineProfile,
        on_event: Callable[[ControllerEvent], None] | None = None,
    ) -> None:
        self.ctx = ctx
        self.port = port
        self.machine = machine
        self.log = EventLog()
        self._extra = on_event
        self.controller = Controller(
            lambda: ctx.open_transport(port, machine.baud), self._on_event, 20.0, profile=machine
        )

    @property
    def transport(self) -> Transport | None:
        return self.controller.transport

    def _on_event(self, ev: ControllerEvent) -> None:
        self.log(ev)
        if self._extra is not None:
            self._extra(ev)

    def __enter__(self) -> MachineSession:
        try:
            self.controller.connect()
        except ConnectError as exc:
            raise MachineFault(str(exc)) from exc
        except KerfError:
            raise
        except OSError as exc:  # pragma: no cover - transport errors surface as ConnectError
            raise MachineFault(f"cannot open {self.port}: {exc}") from exc
        end = time.monotonic() + 3.0  # first status, and WCO so MPos can become WPos
        while (
            self.controller.last_status is None or self.log.wco is None
        ) and time.monotonic() < end:
            time.sleep(0.01)
        return self

    def __exit__(
        self,
        et: type[BaseException] | None,
        ev: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        self.controller.set_safety_ack(False)
        with contextlib.suppress(Exception):
            self.controller.disconnect()


@contextlib.contextmanager
def sigint_flag() -> Iterator[threading.Event]:
    """Remember Ctrl-C: SIGINT sets the yielded event and still raises KeyboardInterrupt.

    Python discards an exception raised inside a gc callback or ``__del__``, so the raise
    alone can lose a stop request. An ignored SIGINT stays ignored; off the main thread no
    handler can be installed and the event is never set.
    """
    seen = threading.Event()
    if (
        threading.current_thread() is not threading.main_thread()
        or signal.getsignal(signal.SIGINT) is signal.SIG_IGN
    ):
        yield seen
        return

    def handler(_signum: int, _frame: object) -> None:
        seen.set()
        raise KeyboardInterrupt

    old = signal.signal(signal.SIGINT, handler)
    try:
        yield seen
    finally:
        signal.signal(signal.SIGINT, signal.default_int_handler if old is None else old)


def _check_cancelled(cancelled: Callable[[], bool] | None) -> None:
    if cancelled is not None and cancelled():
        raise KeyboardInterrupt


def wait_job(
    handle: JobHandle,
    controller: Controller,
    poll: float = 0.1,
    on_tick: Callable[[], None] | None = None,
    cancelled: Callable[[], bool] | None = None,
) -> None:
    """Block until JobFinished (A8). Raises MachineFault on failure; KeyboardInterrupt passes.
    ``on_tick`` runs after every poll that finds the job still going. ``cancelled`` is checked
    every poll and raises KeyboardInterrupt when true."""
    _check_cancelled(cancelled)
    while not handle.wait(poll):
        _check_cancelled(cancelled)
        if on_tick is not None:
            on_tick()
        if controller.state in (ControllerState.DISCONNECTED, ControllerState.ERROR):
            if handle.wait(2.0):
                break
            raise MachineFault("connection to the machine was lost")
    if handle.ok is not True:
        raise MachineFault(f"job failed: {handle.reason or 'unknown reason'}")


def wait_future(fut: Future[Any], timeout: float = 120.0) -> None:
    try:
        fut.result(timeout)
    except TimeoutError as exc:
        raise MachineFault("timed out waiting for the machine") from exc
    except KerfError as exc:
        if isinstance(exc, MachineFault | UsageError):
            raise
        if isinstance(exc, CapabilityError):
            raise
        raise MachineFault(str(exc)) from exc


# ------------------------------------------------------------------------ job service


@dataclass(slots=True)
class RunningJob:
    handle: JobHandle
    plan: JobPlan
    issues: tuple[IssueLike, ...]
    lines: int = 0
    extras: dict[str, Any] = field(default_factory=dict)


class JobService:
    """The only path that starts a job (plan §5 4b).

    Order: plan, transforms, preflight with live facts, gate (safety ack set and no block
    issue), emit, ``Controller.run_job``. The controller itself does not gate ``run_job``;
    this class is the safety gate, so nothing here may be bypassed.
    """

    def __init__(
        self,
        ctx: AppContext,
        session: MachineSession,
        *,
        preflight_fn: PreflightFn | None = None,
        emit_fn: EmitFn | None = None,
    ) -> None:
        self.ctx = ctx
        self.session = session
        self.controller = session.controller
        self.machine = session.machine
        self._preflight = preflight_fn or default_preflight
        self._emit = emit_fn or default_emit

    # -- live facts -------------------------------------------------------------------
    def _wpos_of(self, st: StatusReport | None) -> Pt | None:
        """WPos from a report: reported directly, or MPos minus the last known WCO."""
        if st is None:
            return None
        if st.wpos is not None:
            return st.wpos
        wco = st.wco or self.session.log.wco
        if st.mpos is None or wco is None:
            return None
        return Pt(st.mpos.x - wco.x, st.mpos.y - wco.y)

    def live_facts(self) -> LiveInfo:
        st = self.controller.last_status
        return LiveInfo(
            self.controller.settings(),
            st.state if st is not None else MachineState.UNKNOWN,
            self._wpos_of(st),
            self.controller.safety_ack,
        )

    def wpos(self, timeout: float = 2.0) -> Pt | None:
        """A fresh work position: wait for a status report newer than the call."""
        before = self.controller.last_status
        end = time.monotonic() + timeout
        while time.monotonic() < end:
            st = self.controller.last_status
            if st is not None and st is not before and st.state is MachineState.IDLE:
                return self._wpos_of(st)
            time.sleep(0.01)
        return self._wpos_of(self.controller.last_status)

    def go_to(self, pt: Pt) -> None:
        feed = self.ctx.prefs().jog_feed_mm_min
        wait_future(self.controller.go_to(pt.x, pt.y, feed))

    # -- steps 1-3 --------------------------------------------------------------------
    def prepare(self, doc: Document, assets: AssetStore, opts: JobOptions) -> PreparedJob:
        live = self.live_facts()
        d, plan, jctx = plan_and_transform(
            doc, assets, self.machine, opts, opts.wpos if opts.wpos is not None else live.wpos
        )
        issues = tuple(
            self._preflight(plan, d, jctx, self.machine, self.ctx.fixture(self.machine), live)
        )
        return PreparedJob(d, plan, jctx, issues, live)

    def _gate(self, prepared: PreparedJob) -> None:
        if not self.controller.safety_ack:
            raise SafetyAckRequired(
                "the session safety acknowledgement is required (--confirm-safety)"
            )
        blocks = [i for i in prepared.issues if i.severity == "block"]
        if blocks:
            raise PreflightBlocked(blocks)

    def _acknowledge(self, confirm_safety: bool) -> None:
        if confirm_safety:
            self.controller.set_safety_ack(True)

    # -- start a job -------------------------------------------------------------------
    def start(
        self,
        doc: Document,
        assets: AssetStore,
        opts: JobOptions,
        *,
        confirm_safety: bool,
        cancelled: Callable[[], bool] | None = None,
    ) -> RunningJob:
        self._acknowledge(confirm_safety)
        prepared = self.prepare(doc, assets, opts)
        self._gate(prepared)
        lines = list(self._emit(prepared.plan, self.machine.s_max, self.machine.air))
        _check_cancelled(cancelled)  # last chance before anything is streamed
        try:
            handle = self.controller.run_job(
                lines, len(lines), est_seconds=prepared.plan.est_seconds
            )
        except BusyError as exc:
            raise MachineFault(str(exc)) from exc
        except ValueError as exc:
            raise KerfError(f"cannot stream this job: {exc}") from exc
        return RunningJob(handle, prepared.plan, prepared.issues, len(lines))

    def frame(
        self,
        doc: Document,
        assets: AssetStore,
        opts: JobOptions,
        *,
        confirm_safety: bool,
        power_pct: float | None = None,
    ) -> tuple[Rect, Future[None]]:
        self._acknowledge(confirm_safety)
        prepared = self.prepare(doc, assets, opts)
        self._gate(prepared)
        rect = prepared.plan.bounds or prepared.plan.travel_bounds
        if rect is None:
            raise KerfError("nothing to frame: the project produces no toolpaths")
        pct = self.machine.frame_power_pct if power_pct is None else power_pct
        try:
            fut = self.controller.frame(rect, pct, DEFAULT_FRAME_FEED)
        except BusyError as exc:
            raise MachineFault(str(exc)) from exc
        return rect, fut


# ------------------------------------------------------------------- document editing


class DocumentService:
    """The current ``Document`` and its assets, with one change callback list; Qt-free.

    ``Document`` is immutable, so every mutator builds a new value and returns the *previous*
    one; handing that back to :meth:`replace` restores the model exactly (undo commands keep
    before/after snapshots). Mutators validate the same invariants as the model (unique ids,
    known layers) without re-validating every shape, which keeps edits fast on big documents.
    """

    def __init__(self, doc: Document, assets: AssetStore | None = None) -> None:
        self._doc = doc
        self.assets = assets if assets is not None else AssetStore()
        self._subscribers: list[Callable[[Document, Document], None]] = []

    @property
    def document(self) -> Document:
        return self._doc

    def subscribe(self, fn: Callable[[Document, Document], None]) -> Callable[[], None]:
        """Call ``fn(old, new)`` after every change; returns a function that unsubscribes."""
        self._subscribers.append(fn)

        def unsubscribe() -> None:
            if fn in self._subscribers:
                self._subscribers.remove(fn)

        return unsubscribe

    def _commit(self, new: Document) -> Document:
        old = self._doc
        self._doc = new
        for fn in list(self._subscribers):
            fn(old, new)
        return old

    def replace(self, doc: Document, assets: AssetStore | None = None) -> Document:
        """Swap in ``doc`` wholesale (undo/redo, open); returns the previous document."""
        if assets is not None:
            self.assets = assets
        return self._commit(doc)

    def _check_shapes(self, shapes: Sequence[Shape], layers: Sequence[Layer] | None = None) -> None:
        known = {la.id for la in (self._doc.layers if layers is None else layers)}
        seen: set[UUID] = set()
        for s in shapes:
            if s.id in seen:
                raise ValueError(f"duplicate shape id {s.id}")
            seen.add(s.id)
            if s.layer_id not in known:
                raise ValueError(f"unknown layer {s.layer_id!r}")

    def add_shapes(self, shapes: Iterable[Shape]) -> Document:
        new = list(shapes)
        self._check_shapes([*self._doc.shapes, *new])
        return self._commit(self._doc.model_copy(update={"shapes": [*self._doc.shapes, *new]}))

    def remove_shapes(self, ids: Iterable[UUID]) -> Document:
        gone = set(ids)
        missing = gone - {s.id for s in self._doc.shapes}
        if missing:
            raise KeyError(f"unknown shape ids: {sorted(str(m) for m in missing)}")
        keep = [s for s in self._doc.shapes if s.id not in gone]
        return self._commit(self._doc.model_copy(update={"shapes": keep}))

    def update_shapes(self, shapes: Iterable[Shape]) -> Document:
        """Replace existing shapes by id, keeping their z-order."""
        by_id = {s.id: s for s in shapes}
        missing = by_id.keys() - {s.id for s in self._doc.shapes}
        if missing:
            raise KeyError(f"unknown shape ids: {sorted(str(m) for m in missing)}")
        out = [by_id.get(s.id, s) for s in self._doc.shapes]
        self._check_shapes(out)
        return self._commit(self._doc.model_copy(update={"shapes": out}))

    def update_shape(self, shape: Shape) -> Document:
        return self.update_shapes([shape])

    def set_rotary(self, rotary: RotarySettings | None) -> Document:
        return self._commit(self._doc.model_copy(update={"rotary": rotary}))

    def set_layers(self, layers: Iterable[Layer]) -> Document:
        new = list(layers)
        ids = [la.id for la in new]
        if len(set(ids)) != len(ids):
            raise ValueError("duplicate layer id")
        self._check_shapes(self._doc.shapes, new)
        return self._commit(self._doc.model_copy(update={"layers": new}))
