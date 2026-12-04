"""Fuzzing the GRBL parser: never raises, always a GrblMsg (Q-03)."""

from __future__ import annotations

import time

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from kerf.grbl.protocol import (
    Alarm,
    Bracket,
    Error,
    Feedback,
    Ok,
    Setting,
    Status,
    Unknown,
    Welcome,
    parse_line,
)

_TYPES = (Ok, Error, Alarm, Status, Welcome, Setting, Feedback, Bracket, Unknown)

_FRAGS = st.sampled_from(
    [
        "<",
        ">",
        "|",
        ":",
        ",",
        "Idle",
        "Hold:0",
        "MPos",
        "WPos",
        "WCO",
        "FS",
        "Bf",
        "Ov",
        "Pn",
        "A",
        "Ln",
        "ok",
        "error:",
        "ALARM:",
        "$",
        "=",
        "[",
        "]",
        "MSG",
        "Grbl ",
        "1.1f",
        "-",
        ".",
        "1",
        "99",
        "nan",
        "inf",
        "\r",
        "\n",
        " ",
    ]
)


@pytest.mark.case("Q-03")
@settings(max_examples=500, deadline=None)
@given(st.text())
def test_arbitrary_text(s: str) -> None:
    assert isinstance(parse_line(s), _TYPES)


@pytest.mark.case("Q-03")
@settings(max_examples=500, deadline=None)
@given(st.lists(_FRAGS, max_size=40).map("".join))
def test_grbl_like_fragments(s: str) -> None:
    assert isinstance(parse_line(s), _TYPES)


@pytest.mark.case("Q-03")
def test_ten_kb_unknown() -> None:
    assert isinstance(parse_line("<Idle|" + "x" * 10_000), Unknown)


@pytest.mark.case("Q-03")
def test_one_mb_line_fast() -> None:
    line = "<Idle|MPos:" + "1," * 500_000 + ">"
    t0 = time.perf_counter()
    msg = parse_line(line)
    assert time.perf_counter() - t0 < 0.05
    assert isinstance(msg, Unknown)
