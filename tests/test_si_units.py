"""Engineering prefixes must not move a value across an inclusive field limit."""

import math
import sys
from decimal import Decimal

import pytest

from simulform.board import DesignError
from simulform.signals.lab import MODELS, recipe
from simulform.signals.sweep import parameters
from simulform.signals.waves import number, quantity


@pytest.mark.parametrize(
    ("kind", "key"),
    [
        *((kind, key) for kind in ("pwm", "threephase") for key in ("rbus", "r", "ron")),
        ("rfmatch", "r_load"),
        ("i2c", "cap"),
        ("rs485", "cap"),
        ("can", "cap"),
    ],
)
def test_inclusive_limits_and_the_adjacent_float(kind, key):
    field = MODELS[kind].fields[key]
    if key == "cap":
        nominal = 50 if kind == "i2c" else 100
        limit, outside, scale, suffix = field.hi, math.inf, 9, "nF"
        labels = (f"{nominal}n", f"{nominal}nF", f"{nominal}E3 pF")
    else:
        limit, outside, scale, suffix = field.lo, -math.inf, 6, "µΩ"
        labels = ("100u", "100µΩ", "100μΩ", ".1 mOhm", "1.e2uΩ")
    for text in labels:
        assert number(text) == quantity(text, field.unit) == field.check(text) == limit
    data = recipe(kind)
    parameter = parameters(data)[key]
    cases = parameter.vary(data, f"{field.default}, {labels[1]}")
    assert cases[1].data["config"]["params"][key] == limit
    beyond = math.nextafter(limit, outside)
    invalid = f"{Decimal(repr(beyond)).scaleb(scale)}{suffix}"
    assert quantity(invalid, field.unit) == beyond
    with pytest.raises(DesignError):
        field.check(invalid)
    with pytest.raises(DesignError):
        parameter.vary(data, f"{field.default}, {invalid}")


@pytest.mark.parametrize(
    ("text", "unit", "spice", "si"),
    [
        ("2M", "Ω", 0.002, 0.002),
        ("2MΩ", "Ω", 0.002, 2e6),
        ("2megOhm", "Ω", 2e6, 2e6),
        ("2MHz", "Hz", 0.002, 2e6),
        ("2mHz", "Hz", 0.002, 0.002),
        ("2F", "F", 2.0, 2.0),
        ("2f", "F", 2e-15, 2e-15),
        ("2fF", "F", 2e-15, 2e-15),
        (" \t+.50E+2\u00a0nF ", "F", 5e-8, 5e-8),
        ("-10.0e-2 mV", "V", -1e-4, -1e-4),
        ("1.00E2 µW", "mW", 1e-4, 0.1),
        ("50V", "V/A", 50.0, 50.0),
    ],
)
def test_spice_and_field_conventions(text, unit, spice, si):
    assert number(text) == spice
    assert quantity(text, unit) == si


def test_field_units_convert_by_the_difference_of_decimal_exponents():
    assert quantity("1.724e-8 Ohm*m", "nΩ·m") == 17.24
    assert quantity("0.035mm", "µm") == 35
    assert quantity("100μm", "mm") == 0.1
    assert quantity("0.1mm", "m") == 1e-4
    assert quantity("4.8E+2 Mbps", "bit/s") == 480e6


def test_decimal_digits_beyond_the_binary_midpoint_are_retained():
    # After the milli prefix the first value is exactly halfway between 1 and
    # its successor. Rounding the mantissa before applying the prefix loses this.
    halfway = "1000.00000000000011102230246251565404236316680908203125"
    above = halfway + "1"
    for value, expected in [(halfway, 1.0), (above, math.nextafter(1.0, math.inf))]:
        assert number(value + "m") == quantity(value + "mV", "V") == expected
        assert number("-" + value + "E+3u") == -expected


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("1e18TV", 1e30),
        ("-1e45fV", -1e30),
        ("1e-330TV", 1e-318),
        ("2.2250738585072014e-302uV", sys.float_info.min),
        ("2.225073858507201e-302uV", math.nextafter(sys.float_info.min, 0.0)),
        ("-2.5e-318uV", -math.ulp(0.0)),
        ("3e-324V", math.ulp(0.0)),
    ],
)
def test_only_the_final_exponent_matters(text, expected):
    assert number(text) == quantity(text, "V") == expected


def test_long_padded_exponents_and_signed_zero():
    pad = "0" * 6000
    text = "5e-" + pad + "2uV"
    assert number(text) == quantity(text, "V") == 5e-8
    for sign in ("+", "-"):
        zero = "-0.00e" + sign + "9" * 6000 + "uV"
        assert math.copysign(1, number(zero)) == math.copysign(1, quantity(zero, "V")) == -1
        with pytest.raises(DesignError):
            quantity("1e" + sign + "9" * 6000 + "uV", "V")
    with pytest.raises(DesignError):
        number(pad + "1.0.0 V")
    with pytest.raises(DesignError):
        quantity(pad + "1.0.0 V", "V")


@pytest.mark.parametrize(
    "text",
    [
        "1.0000000000000002e30",
        "-1.0000000000000002e18TV",
        "1e999mV",
        "-1e-999V",
        "2.47e-318uV",
        "nan",
        math.inf,
        -math.inf,
        True,
        None,
        "",
        ".",
        "1e+",
        "1.2.3",
        "1e2e3",
        "1_000",
        "0x1p4",
        "1u V",
        "1µμV",
        "1Vextra",
    ],
)
def test_invalid_out_of_range_or_silently_rounded_to_zero(text):
    with pytest.raises(DesignError):
        number(text)
    with pytest.raises(DesignError):
        quantity(text, "V")
