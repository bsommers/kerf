"""Streamer flow control: character counting, ping-pong, comment stripping (S-01..S-04, A22)."""

from __future__ import annotations

import random

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from kerf.core.errors import StreamerDesync
from kerf.grbl.protocol import Error, Ok
from kerf.grbl.streamer import Streamer, iter_stream_lines, strip_gcode_line


@pytest.mark.case("S-01")
@given(
    rx=st.integers(min_value=16, max_value=256),
    lens=st.lists(st.integers(min_value=0, max_value=100), min_size=1, max_size=80),
    seed=st.integers(min_value=0, max_value=10_000),
)
@settings(max_examples=150, deadline=None)
def test_char_count_never_exceeds_usable_and_acks_are_fifo(
    rx: int, lens: list[int], seed: int
) -> None:
    rng = random.Random(seed)  # noqa: S311 - deterministic test RNG
    s = Streamer(rx)
    lines = ["G" * min(n, rx - 2) for n in lens]
    queue = list(lines)
    in_flight: list[str] = []
    acked: list[str] = []
    while queue or in_flight:
        progressed = False
        while queue and s.can_send(queue[0]):
            line = queue.pop(0)
            s.on_sent(line)
            in_flight.append(line)
            progressed = True
            assert s.in_flight <= rx - 1
            assert s.in_flight == sum(len(x) + 1 for x in in_flight)
        if in_flight and (not progressed or rng.random() < 0.5):
            acked.append(s.on_ack(Ok()))
            assert acked[-1] == in_flight.pop(0)
        assert s.in_flight <= rx - 1
    assert acked == lines
    assert s.in_flight == 0


@pytest.mark.case("S-02")
def test_line_at_usable_limit_fits_and_longer_raises() -> None:
    s = Streamer(128)
    ok_line = "G" * 126  # cost 127 == rx_buffer - 1
    assert s.can_send(ok_line)
    s.on_sent(ok_line)
    assert s.in_flight == 127
    assert not s.can_send("G")
    s.on_ack(Ok())
    with pytest.raises(ValueError, match="exceeds"):
        s.can_send("G" * 127)
    with pytest.raises(ValueError, match=r"."):
        s.on_sent("G" * 200)
    assert s.in_flight == 0


@pytest.mark.case("S-02")
def test_on_sent_without_room_raises() -> None:
    s = Streamer(16)
    s.on_sent("G" * 10)
    with pytest.raises(ValueError, match=r"."):
        s.on_sent("G" * 10)


@pytest.mark.case("S-03")
@pytest.mark.parametrize("msg", [Ok(), Error(20)])
def test_ack_with_nothing_pending_is_desync(msg: Ok | Error) -> None:
    s = Streamer(128)
    with pytest.raises(StreamerDesync):
        s.on_ack(msg)
    s.on_sent("G0 X1")
    assert s.on_ack(msg) == "G0 X1"
    with pytest.raises(StreamerDesync):
        s.on_ack(msg)


@pytest.mark.case("S-04")
@given(lens=st.lists(st.integers(min_value=1, max_value=60), min_size=1, max_size=40))
@settings(max_examples=60, deadline=None)
def test_ping_pong_allows_one_in_flight(lens: list[int]) -> None:
    s = Streamer(128, "ping_pong")
    for n in lens:
        line = "X" * n
        assert s.can_send(line)
        s.on_sent(line)
        assert s.pending == 1
        assert not s.can_send("G0")
        assert s.on_ack(Ok()) == line
        assert s.pending == 0


@pytest.mark.case("S-04")
def test_ping_pong_still_rejects_oversize() -> None:
    s = Streamer(32, "ping_pong")
    with pytest.raises(ValueError, match=r"."):
        s.can_send("G" * 40)


def test_bad_construction() -> None:
    with pytest.raises(ValueError, match=r"."):
        Streamer(1)
    with pytest.raises(ValueError, match=r"."):
        Streamer(128, "bogus")  # type: ignore[arg-type]


@pytest.mark.case("S-02")
def test_strip_comments_and_blank_lines_with_source_map() -> None:
    src = ["; header", "G21 (units)", "", "  ", "G1 X1 ; move", "(only comment)", "M5 S0"]
    assert [strip_gcode_line(x) for x in src][:2] == ["", "G21"]
    assert list(iter_stream_lines(src)) == [(1, "G21"), (4, "G1 X1"), (6, "M5 S0")]


@pytest.mark.case("S-02")
def test_sent_index_to_source_line_map_and_clear() -> None:
    s = Streamer(128)
    for sent, (src, text) in enumerate(iter_stream_lines(["; c", "G0 X1", "", "G0 X2"])):
        s.on_sent(text, src)
        assert s.source_line(sent) == src
    assert s.sent_count == 2
    s.on_ack(Ok())
    assert s.last_source == 1
    s.clear()
    assert s.in_flight == 0
    assert s.pending == 0
    with pytest.raises(StreamerDesync):
        s.on_ack(Ok())
