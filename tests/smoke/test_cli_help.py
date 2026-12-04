"""L-01 (Task 1 scope): top-level `kerf --help` / `--version` work; bad usage exits 2."""

import subprocess
import sys

import pytest

import kerf
from kerf.cli import main


def _run(*args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "-m", "kerf", *args], capture_output=True, text=True, timeout=60
    )


@pytest.mark.case("L-01")
def test_module_help_exits_zero() -> None:
    r = _run("--help")
    assert r.returncode == 0, r.stderr
    assert r.stdout.startswith("usage: kerf")


@pytest.mark.case("L-01")
def test_version() -> None:
    r = _run("--version")
    assert r.returncode == 0
    assert r.stdout.strip() == f"kerf {kerf.__version__}"


@pytest.mark.case("L-01")
def test_no_args_prints_help_and_exits_zero(capsys: pytest.CaptureFixture[str]) -> None:
    assert main([]) == 0
    assert "usage: kerf" in capsys.readouterr().out


@pytest.mark.case("L-01")
def test_unknown_subcommand_exits_two() -> None:
    r = _run("frobnicate")
    assert r.returncode == 2
    assert "usage: kerf" in r.stderr
    assert "Traceback" not in r.stderr
