"""`kerf` command line (plan 4.7, A27).

``kerf [global options] <command> [command options] [arg ...]``. Exit codes: 0 success, 1
runtime error, 2 usage error, 3 safety refusal, 4 machine error, 130 interrupted.
"""

from __future__ import annotations

import argparse
import dataclasses
import json
import logging
import os
import sys
import traceback
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from pydantic import BaseModel, ValidationError

from kerf import __version__
from kerf.app.commands import REGISTRY, Result
from kerf.app.context import AppContext, GlobalOptions
from kerf.app.services import MachineFault, PreflightBlocked, UsageError
from kerf.core.errors import (
    BusyError,
    ConnectError,
    GrblCommandError,
    KerfError,
    SafetyAckRequired,
    StreamerDesync,
)
from kerf.core.units import Unit
from kerf.grbl.transport import TransportClosed

EXIT_OK, EXIT_ERROR, EXIT_USAGE, EXIT_SAFETY, EXIT_MACHINE, EXIT_INTERRUPTED = 0, 1, 2, 3, 4, 130
_PROG = "kerf"
_ORIGINS = ["absolute", "user", "current"]
_ANCHORS = ["tl", "tc", "tr", "ml", "mc", "mr", "bl", "bc", "br"]
_SERVER_ACTIONS = "run|status|queue|submit|check|cancel|confirm|stop"
_SAFETY = (
    "required for commands that fire the laser; without it the command exits 3 and sends nothing"
)


@dataclass(frozen=True)
class Binding:
    registry_id: str
    help: str
    configure: Callable[[argparse.ArgumentParser], None]
    build: Callable[[argparse.Namespace], BaseModel]


def _model(cid: str, **kw: Any) -> BaseModel:
    return REGISTRY[cid].params(**kw)


def _confirm(p: argparse.ArgumentParser) -> None:
    p.add_argument("--confirm-safety", action="store_true", help=_SAFETY)


def _origin(p: argparse.ArgumentParser) -> None:
    p.add_argument("--origin", choices=_ORIGINS, help="origin mode (default: the project's)")
    p.add_argument("--anchor", choices=_ANCHORS, help="job anchor point (default: the project's)")


def _lib(
    p: argparse.ArgumentParser, actions: str, with_category: bool = False, with_laser: bool = False,
    with_overwrite: bool = False,
) -> None:  # fmt: skip
    if with_category:
        p.add_argument("--category", metavar="C", help="only materials in this category")
    if with_laser:
        p.add_argument("--laser", metavar="ID", help="laser profile id (default: the machine)")
    if with_overwrite:
        p.add_argument("--overwrite", action="store_true", help="replace existing entries")
    p.add_argument("action", choices=actions.split("|"), metavar=f"{{{actions}}}")
    p.add_argument("args", nargs="*", metavar="ARG", help="arguments of the action")


def _bindings() -> dict[str, Binding]:
    def project(p: argparse.ArgumentParser) -> None:
        p.add_argument("project", type=Path, metavar="PROJECT", help="a .kerf project file")

    def gcode_cfg(p: argparse.ArgumentParser) -> None:
        p.add_argument("-o", "--output", type=Path, metavar="FILE", help="write here, not stdout")
        _origin(p)
        p.add_argument("--offset", metavar="X,Y", help="shift the job by this much")
        p.add_argument("--register", type=Path, metavar="POINTS.json", dest="register_points",
                       help="registration points (design and machine)")  # fmt: skip
        project(p)

    def preview_cfg(p: argparse.ArgumentParser) -> None:
        p.add_argument("-o", "--output", type=Path, metavar="FILE", help="PNG to write")
        p.add_argument("--px-per-mm", type=float, default=2.0, metavar="N", help="default 2")
        project(p)

    def probe_cfg(p: argparse.ArgumentParser) -> None:
        p.add_argument("-o", "--output", type=Path, metavar="FILE", help="write JSON here")

    def frame_cfg(p: argparse.ArgumentParser) -> None:
        _confirm(p)
        p.add_argument("--power", type=float, metavar="PCT", help="frame power in percent")
        project(p)

    def run_cfg(p: argparse.ArgumentParser) -> None:
        _confirm(p)
        _origin(p)
        project(p)

    def simulate_cfg(p: argparse.ArgumentParser) -> None:
        g = p.add_mutually_exclusive_group()
        g.add_argument("--speed", type=float, metavar="N",
                       help="playback speed, greater than 0 up to 1000 (default 100)")  # fmt: skip
        g.add_argument("--instant", action="store_true", help="no motion delay at all")
        p.add_argument("--png", type=Path, metavar="FILE", help="PNG of what the simulator ran")
        p.add_argument(
            "--px-per-mm", type=float, default=2.0, metavar="N", help="default 2, max 10"
        )
        _origin(p)
        project(p)

    def batch_cfg(p: argparse.ArgumentParser) -> None:
        _confirm(p)
        p.add_argument("--resume", action="store_true", help="continue a partial run")
        p.add_argument("batchfile", type=Path, metavar="BATCHFILE", help="a .kerfbatch.toml file")

    def grid_cfg(p: argparse.ArgumentParser) -> None:
        p.add_argument("--powers", metavar="MIN:MAX:STEP", default="10:100:10")
        p.add_argument("--speeds", metavar="MIN:MAX:STEP", default="1000:5000:1000")
        p.add_argument("--cell", metavar="SIZE", default="10", help="square size (default 10)")
        p.add_argument("--gap", metavar="SIZE", default="3", help="gap between squares")
        p.add_argument("-o", "--output", type=Path, metavar="FILE", required=True)

    def server_cfg(p: argparse.ArgumentParser) -> None:
        p.add_argument(
            "--bind",
            default="127.0.0.1",
            metavar="ADDR",
            help="run: loopback address for TCP (127.0.0.1 or ::1)",
        )
        p.add_argument(
            "--tcp-port",
            type=int,
            default=47823,
            metavar="N",
            help="TCP port to listen on or connect to (default 47823; 0 disables)",
        )
        p.add_argument(
            "--tcp",
            action="store_true",
            help="connect over loopback TCP with the token, not the Unix socket",
        )
        p.add_argument(
            "--token-file",
            type=Path,
            metavar="FILE",
            help="token for --tcp (default: the server's token file)",
        )
        p.add_argument("--name", metavar="NAME", help="submit: job name (default: file name)")
        _origin(p)
        p.add_argument(
            "action", choices=_SERVER_ACTIONS.split("|"), metavar=f"{{{_SERVER_ACTIONS}}}"
        )
        p.add_argument(
            "args",
            nargs="*",
            metavar="ARG",
            help="PROJECT for submit; JOB for check, cancel and confirm",
        )

    def ns_dict(ns: argparse.Namespace, *names: str) -> dict[str, Any]:
        return {n: getattr(ns, n) for n in names}

    def lib(cid: str) -> Callable[[argparse.Namespace], BaseModel]:
        fields = {f for f in REGISTRY[cid].params.model_fields if f not in ("action", "args")}

        def build(ns: argparse.Namespace) -> BaseModel:
            kw = {n: getattr(ns, n) for n in fields if hasattr(ns, n)}
            return _model(cid, action=ns.action, args=list(ns.args), **kw)

        return build

    def no_args(cid: str) -> Callable[[argparse.Namespace], BaseModel]:
        return lambda _ns: _model(cid)

    def simple(cid: str, *names: str) -> Callable[[argparse.Namespace], BaseModel]:
        return lambda ns: _model(cid, **ns_dict(ns, *names))

    return {
        "gcode": Binding("export.gcode", "export G-code", gcode_cfg,
                         simple("export.gcode", "project", "output", "origin", "anchor", "offset",
                                "register_points")),
        "preview": Binding("preview", "render a PNG preview", preview_cfg,
                           simple("preview", "project", "output", "px_per_mm")),
        "check": Binding("check", "preflight a project offline", project,
                         simple("check", "project")),
        "ports": Binding("ports", "list serial ports", lambda p: None, no_args("ports")),
        "probe": Binding("machine.probe", "read machine settings (read-only)", probe_cfg,
                         simple("machine.probe", "output")),
        "home": Binding("machine.home", "home the machine", lambda p: None,
                        no_args("machine.home")),
        "unlock": Binding("machine.unlock", "clear an alarm lock", lambda p: None,
                          no_args("machine.unlock")),
        "frame": Binding("job.frame", "trace the job outline", frame_cfg,
                         simple("job.frame", "project", "confirm_safety", "power")),
        "run": Binding("job.run", "run a project on the machine", run_cfg,
                       simple("job.run", "project", "confirm_safety", "origin", "anchor")),
        "simulate": Binding("job.simulate", "dry-run a project on the built-in simulator",
                            simulate_cfg,
                            simple("job.simulate", "project", "speed", "instant", "png",
                                   "px_per_mm", "origin", "anchor")),
        "batch": Binding("batch.run", "run a batch file", batch_cfg,
                         simple("batch.run", "batchfile", "confirm_safety", "resume")),
        "server": Binding("server", "headless job server: " + _SERVER_ACTIONS, server_cfg,
                          lib("server")),
        "testgrid": Binding("testgrid", "generate a material test grid", grid_cfg,
                            simple("testgrid", "output", "powers", "speeds", "cell", "gap")),
        "materials": Binding("materials", "material library: list|show|export|import",
                             lambda p: _lib(p, "list|show|export|import", True, True, True),
                             lib("materials")),
        "presets": Binding("presets", "layer presets: list|show|export|import",
                           lambda p: _lib(p, "list|show|export|import", with_overwrite=True),
                           lib("presets")),
        "machines": Binding("machines", "machine profiles: list|show|export|import",
                            lambda p: _lib(p, "list|show|export|import"), lib("machines")),
    }  # fmt: skip


def cli_bindings() -> dict[str, str]:
    """Subcommand name -> registry command id (used by the surface parity test)."""
    return {name: b.registry_id for name, b in _bindings().items()}


class _Parser(argparse.ArgumentParser):
    def error(self, message: str) -> Any:
        self.print_usage(sys.stderr)
        self.exit(EXIT_USAGE, f"{self.prog}: error: {message}\n")


def build_parser() -> argparse.ArgumentParser:
    parser = _Parser(
        prog=_PROG,
        usage=f"{_PROG} [global options] <command> [command options] [arg ...]",
        description="GRBL laser engraving and cutting: design, plan, and run jobs.",
        epilog="Global options go before the command: kerf --port fake:// run PROJECT",
    )
    parser.add_argument("--version", action="version", version=f"kerf {__version__}")
    parser.add_argument("-v", "--verbose", action="count", default=0,
                        help="more diagnostics on stderr; -vv shows tracebacks")  # fmt: skip
    parser.add_argument("-q", "--quiet", action="store_true", help="suppress informational output")
    parser.add_argument("--json", action="store_true", help="machine-readable output on stdout")
    parser.add_argument("--units", choices=["mm", "in"], help="display and default length units")
    parser.add_argument("--machine", metavar="ID", help="machine profile (default: from prefs)")
    parser.add_argument("--port", metavar="PORT", help="serial port, 'auto' or fake://...")
    parser.add_argument("--no-color", action="store_true", help="never use color")
    sub = parser.add_subparsers(dest="command", metavar="<command>", parser_class=_Parser)
    for name, b in _bindings().items():
        sp = sub.add_parser(
            name,
            prog=f"{_PROG} {name}", help=b.help, description=b.help.capitalize() + ".",
                            usage=None)  # fmt: skip
        b.configure(sp)
    return parser


# ------------------------------------------------------------------------- run


def exit_code_for(exc: BaseException) -> int:
    if isinstance(exc, UsageError):
        return EXIT_USAGE
    if isinstance(exc, SafetyAckRequired | PreflightBlocked):
        return EXIT_SAFETY
    if isinstance(
        exc, MachineFault | ConnectError | GrblCommandError | BusyError | TransportClosed
        | StreamerDesync,
    ):  # fmt: skip
        return EXIT_MACHINE
    return EXIT_ERROR


class _StderrHandler(logging.Handler):
    def emit(self, record: logging.LogRecord) -> None:
        print(f"kerf: {record.getMessage()}", file=sys.stderr)


def _configure_logging(verbose: int) -> None:
    logger = logging.getLogger("kerf")
    if not any(isinstance(h, _StderrHandler) for h in logger.handlers):
        logger.addHandler(_StderrHandler())
    logger.setLevel(
        logging.DEBUG if verbose >= 2 else logging.INFO if verbose == 1 else logging.WARNING
    )


def _one_line(text: str) -> str:
    return " ".join(text.split()) or "failed"


def _fail(exc: BaseException, verbose: int) -> int:
    if verbose >= 2:
        traceback.print_exc()
    if isinstance(exc, ValidationError):
        err = exc.errors()[0]
        msg = f"invalid {'.'.join(str(x) for x in err['loc'])}: {err['msg']}"
    else:
        msg = str(exc) or type(exc).__name__
    if not isinstance(exc, KerfError | ValidationError | OSError | ValueError):
        msg = f"internal error ({type(exc).__name__}): {msg}"
    print(f"kerf: error: {_one_line(msg)}", file=sys.stderr)
    return exit_code_for(exc)


def _emit(res: Result, opts: GlobalOptions) -> None:
    for n in res.notes:
        if not opts.quiet:
            print(f"kerf: {_one_line(n)}", file=sys.stderr)
    if opts.json:
        print(json.dumps(res.data, indent=2, sort_keys=True, default=str))
    elif res.text and not (opts.quiet and res.informational):
        print(res.text)


def _options(ns: argparse.Namespace) -> GlobalOptions:
    return GlobalOptions(
        machine=ns.machine,
        port=ns.port,
        units=Unit(ns.units) if ns.units else None,
        json=ns.json,
        quiet=ns.quiet,
        verbose=ns.verbose,
        no_color=ns.no_color or "NO_COLOR" in os.environ,
    )


def main(argv: Sequence[str] | None = None, ctx: AppContext | None = None) -> int:
    parser = build_parser()
    try:
        ns = parser.parse_args(sys.argv[1:] if argv is None else list(argv))
    except SystemExit as exc:
        return exc.code if isinstance(exc.code, int) else EXIT_OK
    if ns.command is None:
        parser.print_help()
        return EXIT_OK
    opts = _options(ns)
    _configure_logging(opts.verbose)
    binding = _bindings()[ns.command]
    try:
        app = dataclasses.replace(ctx or AppContext.from_env(), options=opts)
        params = binding.build(ns)
        res = REGISTRY[binding.registry_id].handler(app, params)
        _emit(res, opts)
        return res.exit_code
    except KeyboardInterrupt:
        print("kerf: interrupted", file=sys.stderr)
        return EXIT_INTERRUPTED
    except Exception as exc:
        return _fail(exc, opts.verbose)


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
