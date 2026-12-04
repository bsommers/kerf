"""Unit tests for kerf.core.units (length parsing, formatting, mm/in conversion)."""

from __future__ import annotations

import math

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from kerf.core.errors import UnitParseError
from kerf.core.units import Unit, format_length, from_mm, parse_length, to_mm

# database=None keeps hypothesis from writing a .hypothesis/ dir at the repo root.
NO_DB = settings(database=None)
FINITE_MM = st.floats(min_value=-1e6, max_value=1e6, allow_nan=False, allow_infinity=False)


@pytest.mark.case("U-01")
def test_parse_length_basic_units() -> None:
    assert parse_length("25.4mm", Unit.IN) == 25.4
    assert parse_length("1in", Unit.MM) == 25.4
    assert parse_length("10", Unit.MM) == 10
    assert parse_length("10", Unit.IN) == pytest.approx(254.0)


@pytest.mark.case("U-02")
@pytest.mark.parametrize(
    ("text", "expected_mm"),
    [
        ("3/8 in", 9.525),
        ("1 1/2in", 38.1),
        (" 1.5 IN ", 38.1),
        ('2"', 50.8),
        ("1 inch", 25.4),
    ],
)
def test_parse_length_fractions_and_aliases(text: str, expected_mm: float) -> None:
    assert parse_length(text, Unit.MM) == pytest.approx(expected_mm)


@pytest.mark.case("U-03")
@pytest.mark.parametrize(
    ("text", "expected_mm"),
    [
        ("0", 0.0),
        ("-5mm", -5.0),
        ("1e3mm", 1000.0),
    ],
)
def test_parse_length_numeric_forms(text: str, expected_mm: float) -> None:
    assert parse_length(text, Unit.MM) == pytest.approx(expected_mm)


@pytest.mark.case("U-03")
def test_parse_length_large_scientific_is_finite() -> None:
    assert math.isfinite(parse_length("1e9", Unit.MM))


@pytest.mark.case("U-04")
@pytest.mark.parametrize(
    "text",
    [
        "",
        "   ",
        "abc",
        "10 cm",
        "1'",
        "1/0 in",
        "nan",
        "inf",
        "10mmm",
        "1e400",
        "--5",
        "1/2/3",
    ],
)
def test_parse_length_rejects_invalid(text: str) -> None:
    with pytest.raises(UnitParseError) as excinfo:
        parse_length(text, Unit.MM)
    assert excinfo.value.text == text


@pytest.mark.case("U-05")
@pytest.mark.parametrize("unit", [Unit.MM, Unit.IN])
@NO_DB
@given(v=FINITE_MM)
def test_mm_conversion_round_trip(unit: Unit, v: float) -> None:
    # abs_tol covers values so small that float division enters the subnormal range.
    assert math.isclose(from_mm(to_mm(v, unit), unit), v, rel_tol=1e-9, abs_tol=1e-12)


@pytest.mark.case("U-05")
@pytest.mark.parametrize("unit", [Unit.MM, Unit.IN])
@NO_DB
@given(mm=FINITE_MM)
def test_format_parse_round_trip(unit: Unit, mm: float) -> None:
    text = format_length(mm, unit, decimals=6)
    assert abs(parse_length(text, unit) - mm) <= 1e-6 * 25.4


def test_format_length_default_decimals() -> None:
    assert format_length(12.7, Unit.MM) == "12.70 mm"
    assert format_length(12.7, Unit.IN) == "0.500 in"


def test_format_length_explicit_decimals() -> None:
    assert format_length(12.7, Unit.MM, decimals=4) == "12.7000 mm"
    assert format_length(25.4, Unit.IN, decimals=1) == "1.0 in"


@pytest.mark.parametrize("unit", [Unit.MM, Unit.IN])
def test_format_length_normalises_negative_zero(unit: Unit) -> None:
    assert format_length(-0.0, unit) == format_length(0.0, unit)
    assert format_length(-0.001, unit, decimals=2) == format_length(0.0, unit, decimals=2)
    assert "-0" not in format_length(-0.001, unit, decimals=2)
