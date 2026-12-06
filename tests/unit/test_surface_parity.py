"""L-06: every capability in the plan's surface table (4.7) is registered once and bound."""

# ruff: noqa: PT018

from __future__ import annotations

import argparse

import pytest

from kerf.app.commands import REGISTRY, Command
from kerf.cli import build_parser, cli_bindings

# (registry id, GUI shortcut, CLI command or None, fires laser) from the plan's table.
TABLE: list[tuple[str, str | None, str | None, bool]] = [
    ("project.new", "Ctrl+N", None, False),
    ("project.open", "Ctrl+O", None, False),
    ("project.save", "Ctrl+S", None, False),
    ("export.gcode", "Ctrl+E", "gcode", False),
    ("preview", "Alt+P", "preview", False),
    ("check", None, "check", False),
    ("ports", None, "ports", False),
    ("machine.probe", None, "probe", False),
    ("machine.home", "Ctrl+H", "home", False),
    ("machine.unlock", None, "unlock", False),
    ("machine.virtual", None, None, False),
    ("machine.jog", None, None, False),
    ("job.frame", "Ctrl+F", "frame", True),
    ("machine.fire", None, None, True),
    ("job.run", "Ctrl+Enter", "run", True),
    ("job.simulate", None, "simulate", False),
    ("job.pause", "Space", None, False),
    ("job.stop", "Esc", None, False),
    ("batch.run", None, "batch", True),
    ("materials", "Ctrl+M", "materials", False),
    ("presets", None, "presets", False),
    ("machines", None, "machines", False),
    ("testgrid", None, "testgrid", False),
    ("server", None, "server", True),  # A28: starts a burn only after a local confirm
    ("rotary.setup", None, None, True),
    ("camera.calibrate", None, None, True),
    ("registration", None, "gcode", False),
]


def _subcommands() -> set[str]:
    parser = build_parser()
    for action in parser._actions:
        if isinstance(action, argparse._SubParsersAction):
            return set(action.choices)
    raise AssertionError("no subcommands")


@pytest.mark.case("L-06")
@pytest.mark.parametrize(("cid", "shortcut", "cli", "fires"), TABLE)
def test_each_table_row_is_registered_with_matching_surfaces(
    cid: str, shortcut: str | None, cli: str | None, fires: bool
) -> None:
    cmd: Command = REGISTRY[cid]
    assert cmd.id == cid and cmd.title
    assert cmd.shortcut == shortcut
    assert cmd.fires_laser is fires
    assert "gui" in cmd.surfaces
    if cli is None:
        assert cmd.cli is None and cmd.surfaces == frozenset({"gui"}), "GUI-only by design"
    else:
        assert cmd.cli is not None and cmd.cli.split()[0] == cli
        assert cmd.surfaces == frozenset({"gui", "cli"})


@pytest.mark.case("L-06")
def test_every_cli_subcommand_is_bound_to_a_registry_command() -> None:
    bound = cli_bindings()
    assert set(bound) == _subcommands()
    for name, cid in bound.items():
        assert REGISTRY[cid].cli is not None and REGISTRY[cid].cli.split()[0] == name  # type: ignore[union-attr]


@pytest.mark.case("L-06")
def test_every_cli_registry_command_has_a_subcommand() -> None:
    subs = _subcommands()
    for cmd in REGISTRY.values():
        if "cli" in cmd.surfaces:
            assert cmd.cli is not None and cmd.cli.split()[0] in subs


@pytest.mark.case("L-06")
def test_registry_has_no_unlisted_commands_and_ids_match_keys() -> None:
    assert set(REGISTRY) == {row[0] for row in TABLE}
    assert all(k == c.id for k, c in REGISTRY.items())


@pytest.mark.case("L-06")
def test_laser_firing_cli_commands_are_exactly_run_frame_batch_server() -> None:
    firing = {c.cli for c in REGISTRY.values() if c.fires_laser and "cli" in c.surfaces}
    assert firing == {"run", "frame", "batch", "server"}


@pytest.mark.case("L-06")
def test_gui_only_commands_refuse_to_run_headless() -> None:
    from kerf.app.context import AppContext
    from kerf.core.errors import KerfError

    for cmd in REGISTRY.values():
        if cmd.surfaces == frozenset({"gui"}):
            with pytest.raises(KerfError, match="GUI"):
                cmd.handler(AppContext.from_env({}), cmd.params())
