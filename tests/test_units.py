"""The GUI, saved lab settings and the case generator must agree on units."""

import pytest

from simulform.board import DesignError
from simulform.signals.lab import recipe
from simulform.signals.schema import Field
from simulform.signals.sweep import parameters, run_cases
from simulform.signals.sweep_results import common_traces
from simulform.signals.waves import number


@pytest.mark.parametrize(
    ("label", "text", "answer"),
    [
        ("Hz", "100MHz", 100e6),
        ("Hz", "100mHz", 0.1),
        ("Hz", "1.25 GHz", 1.25e9),
        ("bit/s", "480Mbps", 480e6),
        ("Bd", "1MBd", 1e6),
        ("Ω", "2.2MΩ", 2.2e6),
        ("Ω", "5mOhm", 0.005),
        ("Ω", "2M", 0.002),
        ("F", "25pF", 25e-12),
        ("F", "1μF", 1e-6),
        ("F", "1F", 1),
        ("s", "30ps", 30e-12),
        ("s", "3ns", 3e-9),
        ("mW", "10mW", 10),
        ("nΩ·m", "17.24nOhm*m", 17.24),
        ("mW", "0.01W", 10),
        ("mW", "10000uW", 10),
        ("mm", "250µm", 0.25),
        ("mm", "0.25mm", 0.25),
        ("µm", "0.035mm", 35),
        ("nΩ·m", "17.24nΩ·m", 17.24),
        ("nΩ·m", "1.724e-8Ω·m", 17.24),
        ("m", "1m", 1),
        ("m", "2mm", 0.002),
        ("m/s", "200Mm/s", 200e6),
        ("dB/m", "0.5dB/m", 0.5),
        ("%", "55%", 55),
        ("°C", "-15°C", -15),
        ("V", "20u", 20e-6),
        ("", "50meg", 50e6),
    ],
)
def test_fields_convert_to_displayed_unit(label, text, answer):
    assert Field("大小", 1.0, label).check(text) == pytest.approx(answer, rel=1e-14, abs=1e-24)
    assert number("1M") == 0.001


@pytest.mark.parametrize(
    ("label", "text"),
    [("Hz", "3V"), ("V", "1uF"), ("W", "4mm"), ("Ω", "2F"), ("Ω", "3MHz"), ("F", "1e999F"), ("", "2V")],
)
def test_mismatched_units_rejected(label, text):
    with pytest.raises(DesignError):
        Field("大小", 1.0, label).check(text)


def test_sweep_uses_displayed_units():
    data = recipe("rfmatch")
    power = parameters(data)["power"]
    cases = power.vary(data, "10mW, 0.02W, 30000µW")
    assert [case.data["config"]["params"]["power"] for case in cases] == pytest.approx([10, 20, 30])
    with pytest.raises(DesignError, match="重复"):
        power.vary(data, "0.01W,10mW")


def test_suggested_jitter_and_special_traces():
    data = recipe("examples/highspeed/ideal-450ps.json")
    for key in ("rj", "sj", "delay_override"):
        p = parameters(data)[key]
        cases = p.vary(data, p.suggestion())
        assert len(cases) == 3 and max(c.value for c in cases) < 1e-9
        assert all(c.capture is not None for c in run_cases(cases))
    for name, trace in [("xtalk", "V(FEXT)"), ("tdr", "V(BACK)")]:
        test = recipe(name)
        length = parameters(test)["length_mm"]
        cases = run_cases(length.vary(test, "30, 60"))
        assert common_traces(cases)[0] == trace
