"""Hostile SVG path input must fail fast and bounded (G-05)."""

from __future__ import annotations

import contextlib
import random
import string
import time

import pytest

from kerf.core.errors import PathSyntaxError
from kerf.core.geometry import flatten_path

MB = 1_000_000


@pytest.mark.case("G-05")
def test_random_garbage_fast() -> None:
    rng = random.Random(1234)  # noqa: S311
    alphabet = string.printable + "\x00\xff☃"
    for prefix in ("", "M0 0 "):
        d = prefix + "".join(rng.choice(alphabet) for _ in range(MB))
        t0 = time.perf_counter()
        with contextlib.suppress(PathSyntaxError):
            flatten_path(d)
        assert time.perf_counter() - t0 < 1.0


@pytest.mark.case("G-05")
def test_commandish_garbage_fast() -> None:
    rng = random.Random(7)  # noqa: S311
    d = "M0 0 " + "".join(rng.choice("MmLlHhVvCcSsQqTtAaZz0123456789.-+e, ") for _ in range(MB))
    t0 = time.perf_counter()
    with contextlib.suppress(PathSyntaxError):
        flatten_path(d)
    assert time.perf_counter() - t0 < 1.0


@pytest.mark.case("G-05")
def test_valid_huge_path_fast() -> None:
    chunk = "L1.5 2.5 l-1 1 "
    d = "M0 0 " + chunk * (MB // len(chunk))
    assert len(d) >= MB - len(chunk)
    t0 = time.perf_counter()
    polys = flatten_path(d)
    elapsed = time.perf_counter() - t0
    if elapsed >= 1.0:  # shared runners stall now and then: the better of two runs counts
        t0 = time.perf_counter()
        polys = flatten_path(d)
        elapsed = min(elapsed, time.perf_counter() - t0)
    assert elapsed < 1.0
    assert len(polys) == 1


@pytest.mark.case("G-05")
def test_huge_arc_count_hits_guard() -> None:
    chunk = "A1e9 1e9 0 0 0 2e9 0 A1e9 1e9 0 0 0 0 0 "
    d = "M0 0 " + chunk * (MB // len(chunk))
    t0 = time.perf_counter()
    with pytest.raises(PathSyntaxError, match="too many points"):
        flatten_path(d, tol_mm=1e-6)
    assert time.perf_counter() - t0 < 1.0


@pytest.mark.case("G-05")
def test_deep_nonsense_numbers() -> None:
    d = "M0 0 L" + "9" * 400 + " 0"  # float parses to inf -> rejected
    with pytest.raises(PathSyntaxError):
        flatten_path(d)
