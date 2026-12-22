"""Task 2: the read-only hardware probe, against a scripted board."""

from __future__ import annotations

import json
from collections import deque
from pathlib import Path

import pytest

from scripts import probe_machine

BANNER = "Grbl 1.1h ['$' for help]"
REPLIES = {
    b"$I\n": ["[VER:1.1h.20190825:]", "[OPT:V,15,128]", "ok"],
    b"$$\n": ["$30=1000", "$32=1", "$22=0", "$100=80.000", "ok"],
    b"$G\n": ["[GC:G0 G54 G17 G21 G90 G94 M5 M9 T0 F0 S0]", "ok"],
    b"?": ["<Alarm|MPos:0.000,0.000,0.000|FS:0,0>"],
}
ALLOWED = [b"$I\n", b"$$\n", b"$G\n", b"?"]


class ScriptedBoard:
    def __init__(self, replies: dict[bytes, list[str]], banner: str | None = BANNER) -> None:
        self.replies = replies
        self.written: list[bytes] = []
        self.lines: deque[str] = deque([banner] if banner else [])
        self.closed = False

    def open(self) -> None:
        pass

    def close(self) -> None:
        self.closed = True

    def write(self, data: bytes) -> None:
        self.written.append(data)
        self.lines.extend(self.replies.get(data, []))

    def write_realtime(self, byte: bytes) -> None:
        self.write(byte)

    def readline(self, timeout_s: float) -> str | None:
        return self.lines.popleft() if self.lines else None


def test_sends_only_the_read_only_commands() -> None:
    board = ScriptedBoard(REPLIES)
    probe_machine.probe(board, timeout_s=0.05)
    assert board.written == ALLOWED


def test_records_every_reply() -> None:
    data = probe_machine.probe(ScriptedBoard(REPLIES), timeout_s=0.05)
    assert data == {
        "banner": BANNER,
        "settings": {"22": "0", "30": "1000", "32": "1", "100": "80.000"},
        "build_info": ["[VER:1.1h.20190825:]", "[OPT:V,15,128]"],
        "parser_state": "[GC:G0 G54 G17 G21 G90 G94 M5 M9 T0 F0 S0]",
        "status": "<Alarm|MPos:0.000,0.000,0.000|FS:0,0>",
    }


def test_a_board_without_a_banner_is_still_probed() -> None:
    board = ScriptedBoard(REPLIES, banner=None)
    assert probe_machine.probe(board, timeout_s=0.05)["banner"] is None
    assert board.written == ALLOWED


@pytest.mark.parametrize("reply", [[], ["error:3"], ["ESP-ROM:esp32s3-20210327"]])
def test_a_device_that_is_not_grbl_is_refused_after_one_command(reply: list[str]) -> None:
    board = ScriptedBoard({b"$I\n": reply}, banner=None)
    with pytest.raises(probe_machine.ProbeError):
        probe_machine.probe(board, timeout_s=0.05)
    assert board.written == [b"$I\n"]


def test_main_writes_the_json_and_closes_the_port(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    board = ScriptedBoard(REPLIES)
    monkeypatch.setattr(probe_machine, "open_transport", lambda port, baud: board)
    out = tmp_path / "probe.json"
    assert probe_machine.main(["--port", "X", "-o", str(out), "--timeout", "0.05"]) == 0
    assert json.loads(out.read_text(encoding="utf-8"))["settings"]["30"] == "1000"
    assert board.closed


def test_main_failure_writes_nothing(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    board = ScriptedBoard({}, banner=None)
    monkeypatch.setattr(probe_machine, "open_transport", lambda port, baud: board)
    out = tmp_path / "probe.json"
    assert probe_machine.main(["--port", "X", "-o", str(out), "--timeout", "0.05"]) == 1
    assert not out.exists()
    assert board.closed
