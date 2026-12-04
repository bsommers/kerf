"""Committed files hold no secrets, host/network details, local paths or personal emails."""

import pytest

from scripts.check_hygiene import repo_files, scan_files, scan_text

# Samples are assembled at runtime so this file itself stays clean.
H, U = "/ho" + "me/", "/Us" + "ers/"
BAD = {
    "private-key": "-----BEGIN RSA PRIV" + "ATE KEY-----",
    "github-token": "gh" + "p_" + "a" * 36,
    "aws-key": "AK" + "IA" + "ABCDEFGHIJKLMNOP",
    "api-key": "sk-" + "ant-" + "x" * 30,
    "home-path": "see " + H + "someone/src/x",
    "windows-user-path": "C:" + "\\Users\\someone\\x",
    "mount-path": "out to /mn" + "t/disk/build",
    "mdns-host": "ssh build" + "box.lo" + "cal",
    "email": "mail me at a.person" + "@" + "gmail.com",
    "ip-address": "host 192.168." + "1.20 or f" + "e80" + ":" + ":1",
}


@pytest.mark.parametrize(("rule", "line"), sorted(BAD.items()))
def test_each_rule_fires(rule: str, line: str) -> None:
    assert rule in {r for _, r, _ in scan_text(line)}


@pytest.mark.parametrize(
    "line",
    [
        "127.0.0.1 and ::1 and 0.0.0.0",
        "docs ranges 203.0.113.1 198.51.100.7 192.0.2.5 2001:db8::1",
        "noreply 1+x@users.noreply.github.com, a@example.com",
        "version 1.1.20170801 and grbl 1.1f and 4.9.0.80.1",
        "localhost.localdomain ~/.config/kerf platformdirs",
        "times 10:30:45 and ratio 3:2:1",
        'escaped "\\n@pytest.mark.unit" in a string',
        "an explicit exception " + H + "x  # hygiene: allow",
    ],
)
def test_clean_lines_pass(line: str) -> None:
    assert list(scan_text(line)) == []


def test_repository_is_clean() -> None:
    assert scan_files(repo_files()) == []
