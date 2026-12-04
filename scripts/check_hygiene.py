"""Fail if repo files hold secrets, host/network details, local paths or personal emails.

Usage: python scripts/check_hygiene.py [PATH ...]
Default: every git-tracked or untracked-unignored file. A line containing `hygiene: allow` is
skipped. Exits 1 and prints `file:line: rule: excerpt` for each finding.
"""

from __future__ import annotations

import ipaddress
import re
import subprocess
import sys
from collections.abc import Iterable, Iterator
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SKIP_SUFFIXES = {
    ".png",
    ".jpg",
    ".jpeg",
    ".gif",
    ".ico",
    ".zip",
    ".kerf",
    ".npy",
    ".pdf",
    ".woff",
    ".woff2",
}
SKIP_FILES = {"uv.lock", "LICENSE"}
ALLOW = "hygiene: allow"

RULES: list[tuple[str, re.Pattern[str]]] = [
    ("private-key", re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----")),
    ("github-token", re.compile(r"\b(gh[pousr]_[A-Za-z0-9]{30,}|github_pat_[A-Za-z0-9_]{30,})")),
    ("aws-key", re.compile(r"\bAKIA[0-9A-Z]{16}\b")),
    ("slack-token", re.compile(r"\bxox[abprs]-[A-Za-z0-9-]{10,}")),
    ("api-key", re.compile(r"\bsk-(ant-)?[A-Za-z0-9_-]{20,}")),
    ("home-path", re.compile(r"(?<![\w.])(/home/|/Users/)[A-Za-z0-9_.-]+")),
    ("windows-user-path", re.compile(r"[A-Za-z]:\\+Users\\+[A-Za-z0-9_.-]+")),
    ("mount-path", re.compile(r"(?<![\w.])/(mnt|media|datanapps|data)/[A-Za-z0-9_.-]+")),
    ("mdns-host", re.compile(r"\b[a-z0-9-]+\.local\b(?!host|domain)")),
]
EMAIL = re.compile(r"(?<![\w\\.%+-])[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b")
EMAIL_OK = re.compile(r"@(users\.noreply\.github\.com|example\.(com|org|net)|anthropic\.com)$")
IPV4 = re.compile(r"(?<![\w.])(\d{1,3}(?:\.\d{1,3}){3})(?![\w.])")
IPV6 = re.compile(r"(?<![\w:])([0-9a-fA-F]{1,4}(?::[0-9a-fA-F]{0,4}){2,7})(?![\w:])")
DOC_NETS = [
    ipaddress.ip_network(n)
    for n in ("192.0.2.0/24", "198.51.100.0/24", "203.0.113.0/24", "2001:db8::/32")
]


def _ip_finding(text: str) -> str | None:
    try:
        ip = ipaddress.ip_address(text)
    except ValueError:
        return None
    if ip.is_loopback or ip.is_unspecified or any(ip in n for n in DOC_NETS):
        return None
    return "ip-address"


def scan_text(text: str) -> Iterator[tuple[int, str, str]]:
    for n, line in enumerate(text.splitlines(), 1):
        if ALLOW in line:
            continue
        for rule, pat in RULES:
            if m := pat.search(line):
                yield n, rule, m.group(0)
        for m in EMAIL.finditer(line):
            if not EMAIL_OK.search(m.group(0)):
                yield n, "email", m.group(0)
        for pat in (IPV4, IPV6):
            for m in pat.finditer(line):
                if rule := _ip_finding(m.group(1)):
                    yield n, rule, m.group(1)


def repo_files() -> list[Path]:
    out = subprocess.run(
        ["git", "ls-files", "-z", "--cached", "--others", "--exclude-standard"],  # noqa: S607
        cwd=ROOT,
        capture_output=True,
        check=True,
    ).stdout.decode()
    return [ROOT / p for p in out.split("\0") if p]


def scan_files(paths: Iterable[Path]) -> list[str]:
    findings = []
    for path in paths:
        if path.suffix.lower() in SKIP_SUFFIXES or path.name in SKIP_FILES or not path.is_file():
            continue
        try:
            text = path.read_text(encoding="utf-8")
        except UnicodeDecodeError:
            continue
        rel = path.relative_to(ROOT) if path.is_relative_to(ROOT) else path
        findings += [
            f"{rel.as_posix()}:{n}: {rule}: {hit[:60]}" for n, rule, hit in scan_text(text)
        ]
    return findings


def main(argv: list[str]) -> int:
    paths = [Path(a).resolve() for a in argv] or repo_files()
    findings = scan_files(paths)
    print("\n".join(findings) if findings else "hygiene: clean")
    return 1 if findings else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
