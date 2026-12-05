"""Linux installer and systemd user unit: IN-01..IN-06 (plan A29, Task 27).

Every run redirects HOME/XDG_* into tmp_path. The package install step is replaced through
KERF_INSTALL_PIP by a stub that links the checkout into the venv (no network, no build).
"""

# ruff: noqa: PT018, S607

from __future__ import annotations

import os
import shutil
import stat
import subprocess
import sys
import sysconfig
from pathlib import Path

import pytest

from tests.support.timebox import timebox  # noqa: F401  (autouse fixture)

pytestmark = pytest.mark.skipif(sys.platform != "linux", reason="Linux installer")

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / "scripts" / "install.sh"
UNIT_TPL = ROOT / "packaging" / "linux" / "kerf-server.service"

STUB = """#!{python}
import os, pathlib
venv = pathlib.Path(os.environ["KERF_VENV"])
site = next((venv / "lib").glob("python*")) / "site-packages"
site.mkdir(parents=True, exist_ok=True)
(site / "kerf-checkout.pth").write_text("{checkout}\\n{deps}\\n")
for name, target in (("kerf", "kerf.cli:main"), ("kerf-gui", "kerf.gui.app:main")):
    mod, fn = target.split(":")
    p = venv / "bin" / name
    body = f"import sys\\nfrom {{mod}} import {{fn}}\\nsys.exit({{fn}}())\\n"
    p.write_text(f"#!{{venv}}/bin/python\\n" + body)
    p.chmod(0o755)
"""

HARDENING = [
    "NoNewPrivileges=yes",
    "ProtectSystem=strict",
    "ProtectHome=read-only",
    "ReadWritePaths=%h/.config/kerf %h/.local/share/kerf %t/kerf",
    "PrivateTmp=yes",
    "RestrictAddressFamilies=AF_UNIX AF_INET AF_INET6",
    "IPAddressAllow=localhost",
    "IPAddressDeny=any",
    "DevicePolicy=closed",
    "DeviceAllow=char-ttyUSB rw",
    "DeviceAllow=char-ttyACM rw",
    "LockPersonality=yes",
    "Restart=on-failure",
]


class Env:
    def __init__(self, tmp: Path) -> None:
        self.home = tmp / "home"
        self.prefix = tmp / "prefix"
        self.home.mkdir()
        stub = tmp / "pipstub"
        deps = sysconfig.get_path("purelib")
        stub.write_text(STUB.format(python=sys.executable, checkout=ROOT, deps=deps))
        stub.chmod(0o755)
        self.env = {
            "PATH": os.environ["PATH"],
            "HOME": str(self.home),
            "KERF_INSTALL_PIP": str(stub),
            "KERF_PYTHON": sys.executable,
            "KERF_UDEV_DIR": str(tmp / "udev"),
            "KERF_VENV_ARGS": "--without-pip",
        }

    def run(self, *args: str, **extra: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            ["bash", str(SCRIPT), *args],
            env={**self.env, **extra},
            capture_output=True,
            text=True,
            timeout=120,
            stdin=subprocess.DEVNULL,
        )

    @property
    def unit(self) -> Path:
        return self.home / ".config/systemd/user/kerf-server.service"

    @property
    def desktop(self) -> Path:
        return self.home / ".local/share/applications/kerf.desktop"

    @property
    def manifest(self) -> Path:
        return self.home / ".local/share/kerf/install-manifest.txt"


def snapshot(root: Path) -> dict[str, tuple[str, bytes | None]]:
    out: dict[str, tuple[str, bytes | None]] = {}
    for p in sorted(root.rglob("*")):
        rel = str(p.relative_to(root))
        if p.is_symlink():
            out[rel] = ("link", os.readlink(p).encode())
        elif p.is_dir():
            out[rel] = ("dir", None)
        else:
            out[rel] = ("file", p.read_bytes())
    return out


@pytest.fixture
def env(tmp_path: Path) -> Env:
    return Env(tmp_path)


@pytest.mark.case("IN-01")
@pytest.mark.parametrize("extra", [[], ["--prefix", "PREFIX"], ["--udev"], ["--enable-service"]])
def test_dry_run_changes_nothing(env: Env, extra: list[str]) -> None:
    args = [str(env.prefix) if a == "PREFIX" else a for a in extra]
    before = snapshot(env.home.parent)
    r = env.run("--dry-run", *args)
    assert r.returncode == 0, r.stderr
    assert "would:" in r.stdout
    assert snapshot(env.home.parent) == before
    assert not env.prefix.exists()


@pytest.mark.case("IN-01")
def test_udev_without_root_refuses_before_writing(env: Env) -> None:
    if os.getuid() == 0:
        pytest.skip("needs a non-root user")
    before = snapshot(env.home.parent)
    r = env.run("--prefix", str(env.prefix), "--udev")
    assert r.returncode != 0
    assert "root" in r.stderr
    assert snapshot(env.home.parent) == before


@pytest.mark.case("IN-02")
def test_prefix_install_creates_everything_and_kerf_runs(env: Env) -> None:
    r = env.run("--prefix", str(env.prefix))
    assert r.returncode == 0, r.stdout + r.stderr
    for w in ("kerf", "kerf-gui"):
        p = env.prefix / "bin" / w
        assert p.is_file() and p.stat().st_mode & stat.S_IXUSR
    assert (env.prefix / "lib/kerf/bin/python").exists()
    assert env.desktop.is_file()
    assert f"Exec={env.prefix}/bin/kerf-gui" in env.desktop.read_text()
    unit = env.unit.read_text()
    assert f"ExecStart={env.prefix}/bin/kerf server run" in unit
    assert "@" not in unit
    manifest = env.manifest.read_text()
    for path in (env.unit, env.desktop, env.prefix / "bin/kerf", env.prefix / "bin/kerf-gui"):
        assert f"file {path}" in manifest
    v = subprocess.run(
        [str(env.prefix / "bin/kerf"), "--version"],
        capture_output=True,
        text=True,
        timeout=60,
        env={"PATH": os.environ["PATH"], "HOME": str(env.home)},
    )
    assert v.returncode == 0, v.stderr
    assert v.stdout.startswith("kerf ")


@pytest.mark.case("IN-02")
def test_user_mode_with_custom_installer_writes_unit_with_home_specifier(
    env: Env, tmp_path: Path
) -> None:
    # A stub that only creates the two commands where `uv tool install` would put them.
    stub = tmp_path / "toolstub"
    stub.write_text(
        '#!/bin/sh\nmkdir -p "$HOME/.local/bin"\n'
        'for n in kerf kerf-gui; do echo "#!/bin/sh" > "$HOME/.local/bin/$n"; '
        'chmod 755 "$HOME/.local/bin/$n"; done\n'
    )
    stub.chmod(0o755)
    r = env.run("--no-desktop", KERF_INSTALL_PIP=str(stub))
    assert r.returncode == 0, r.stdout + r.stderr
    text = env.unit.read_text()
    assert "ExecStart=%h/.local/bin/kerf server run" in text
    assert str(env.home) not in text
    assert not env.desktop.exists()
    assert (env.home / ".local/bin/kerf").exists()


@pytest.mark.case("IN-02")
def test_no_service_and_no_desktop(env: Env) -> None:
    r = env.run("--prefix", str(env.prefix), "--no-service", "--no-desktop")
    assert r.returncode == 0, r.stdout + r.stderr
    assert not env.unit.exists() and not env.desktop.exists()
    assert (env.prefix / "bin/kerf").exists()


@pytest.mark.case("IN-02")
def test_enable_service_enables_but_never_starts(env: Env, tmp_path: Path) -> None:
    log = tmp_path / "systemctl.log"
    fake = tmp_path / "fake-systemctl"
    fake.write_text(f'#!/bin/sh\necho "$@" >> "{log}"\n')
    fake.chmod(0o755)
    r = env.run("--prefix", str(env.prefix), "--enable-service", KERF_SYSTEMCTL=str(fake))
    assert r.returncode == 0, r.stdout + r.stderr
    calls = log.read_text().splitlines()
    assert "--user enable kerf-server.service" in calls
    assert not any("start" in c for c in calls)


@pytest.mark.case("IN-03")
def test_rerun_is_idempotent(env: Env) -> None:
    assert env.run("--prefix", str(env.prefix)).returncode == 0
    first = snapshot(env.home.parent)
    r = env.run("--prefix", str(env.prefix))
    assert r.returncode == 0, r.stdout + r.stderr
    assert snapshot(env.home.parent) == first
    entries = env.manifest.read_text().splitlines()
    assert len(entries) == len(set(entries))


@pytest.mark.case("IN-04")
def test_uninstall_removes_exactly_the_manifest_and_keeps_user_data(env: Env) -> None:
    pre = {
        env.home / ".config/kerf/settings.json": "{}",
        env.home / ".local/share/kerf/materials.db": "db",
        env.home / "project.kerf": "p",
    }
    for p, text in pre.items():
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text)
    before = snapshot(env.home.parent)
    assert env.run("--prefix", str(env.prefix)).returncode == 0
    listed = [
        ln.split(" ", 1)[1]
        for ln in env.manifest.read_text().splitlines()
        if ln.startswith("file ")
    ]
    assert len(listed) >= 4
    r = env.run("--uninstall")
    assert r.returncode == 0, r.stdout + r.stderr
    for p in listed:
        assert not Path(p).exists(), p
    assert not env.manifest.exists()
    assert not (env.prefix / "lib/kerf").exists()
    for p, text in pre.items():
        assert p.read_text() == text
    after = snapshot(env.home.parent)
    added = {k for k in after if k not in before}
    # Only empty directories (config/data dirs, created for the unit) may remain; no files.
    assert all(after[k][0] == "dir" for k in added), sorted(added)
    assert {k for k in before if k not in after} == set()
    # A second uninstall is a no-op.
    assert env.run("--uninstall").returncode == 0


@pytest.mark.case("IN-04")
def test_uninstall_refuses_a_manifest_venv_that_is_not_kerf(env: Env) -> None:
    victim = env.home / "precious"
    (victim / "keep.txt").parent.mkdir(parents=True)
    (victim / "keep.txt").write_text("x")
    env.manifest.parent.mkdir(parents=True, exist_ok=True)
    env.manifest.write_text(f"venv {victim}\nvenv {env.home}/lib/kerf\n")
    (env.home / "lib/kerf").mkdir(parents=True)  # right name but no pyvenv.cfg
    r = env.run("--uninstall")
    assert r.returncode == 0, r.stdout + r.stderr
    assert (victim / "keep.txt").read_text() == "x"
    assert (env.home / "lib/kerf").is_dir()
    assert "refusing to remove" in r.stdout


@pytest.mark.case("IN-05")
def test_unit_template_has_hardening_keys() -> None:
    lines = UNIT_TPL.read_text().splitlines()
    for line in HARDENING:
        assert line in lines, line
    assert "MemoryDenyWriteExecute" not in "\n".join(lines)
    assert "ExecStart=@KERF_BIN@ server run" in lines


@pytest.mark.case("IN-05")
def test_installed_unit_passes_systemd_analyze(env: Env) -> None:
    analyze = shutil.which("systemd-analyze")
    if analyze is None:
        pytest.skip("systemd-analyze not available")
    assert env.run("--prefix", str(env.prefix)).returncode == 0
    r = subprocess.run(
        [analyze, "--user", "verify", str(env.unit)], capture_output=True, text=True, timeout=60
    )
    problems = [ln for ln in r.stderr.splitlines() if "kerf-server" in ln]
    assert r.returncode == 0 and not problems, r.stderr


@pytest.mark.case("IN-06")
def test_shellcheck_clean() -> None:
    sc = shutil.which("shellcheck")
    if sc is None:
        pytest.skip("shellcheck not available")
    r = subprocess.run([sc, str(SCRIPT)], capture_output=True, text=True, timeout=60)
    assert r.returncode == 0, r.stdout


@pytest.mark.case("IN-06")
def test_help_and_bad_flag(env: Env) -> None:
    r = env.run("--help")
    assert r.returncode == 0 and "--uninstall" in r.stdout
    bad = env.run("--bogus")
    assert bad.returncode != 0 and "unknown argument" in bad.stderr


@pytest.mark.case("IN-06")
def test_udev_rule_template_matches_supported_chips() -> None:
    text = (ROOT / "packaging/linux/60-kerf-laser.rules").read_text()
    for vid, pid in (("1a86", "7523"), ("10c4", "ea60")):
        assert vid in text and pid in text
    assert 'GROUP="dialout"' in text and 'MODE="0660"' in text and "kerf-laser" in text


@pytest.mark.case("IN-06")
def test_udev_as_root_writes_rule_when_confirmed(env: Env, tmp_path: Path) -> None:
    if os.getuid() != 0:
        pytest.skip("needs root")
    r = subprocess.run(
        ["bash", str(SCRIPT), "--prefix", str(env.prefix), "--udev"],
        env=env.env,
        input="y\n",
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert r.returncode == 0, r.stderr
    assert (tmp_path / "udev/60-kerf-laser.rules").is_file()
