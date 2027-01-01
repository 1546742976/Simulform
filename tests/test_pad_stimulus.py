"""Pad source semantics and agreement with directly generated ngspice cards."""

import json
from dataclasses import FrozenInstanceError, replace

import numpy as np
import pytest

from simulform.board import DesignError
from simulform.signals.ngspice import find_engine, solve_encoded
from simulform.signals.pad_stimulus import LOAD_KINDS, MAX_POINTS, SHAPES, Drive, Load
from simulform.signals.waves import fmt


def test_immutable_json_roundtrip_and_labels():
    points = [[0.0, 0.25], [30.0, 1.0], [100.0, 0.25]]
    d = Drive.from_data(dict(shape="custom", kind="current", points=points, amplitude=0.005))
    points[1][1] = 0
    assert d.points[1][1] == 1
    with pytest.raises(FrozenInstanceError):
        d.kind = "voltage"
    assert "5 mA" in d.summary()
    for spec in (d, Drive(), *(Load(kind=k) for k in LOAD_KINDS)):
        obj = spec.data()
        assert json.loads(json.dumps(obj, allow_nan=False)) == obj
        assert type(spec).from_data(obj) == spec
        assert hash(type(spec).from_data(obj)) == hash(spec)
    assert "并联" in Load("rc").summary() and "100 pF" in Load("rc").summary()
    assert "串联" in Load("rl").summary() and "10 µH" in Load("rl").summary()
    assert "1 mA" in Load("current").summary()


@pytest.mark.parametrize(
    "spec, field, value",
    [
        (Drive, "shape", "dc\n.control"),
        (Drive, "shape", ["square"]),
        (Drive, "kind", "current\n.end"),
        (Drive, "offset", "-3\n.include file"),
        (Drive, "amplitude", float("nan")),
        (Drive, "amplitude", -1),
        (Drive, "frequency_hz", 0),
        (Drive, "frequency_hz", 1e11),
        (Drive, "phase_deg", True),
        (Drive, "duty_pct", 100.1),
        (Drive, "edge_s", 0),
        (Drive, "points", [(0, 0), (100, "0)\n.control")]),
        (Drive, "points", [[0, 0], [50, 0.3], [50, 1], [100, 0]]),
        (Drive, "points", [(0, 0), (100, 1.01)]),
        (Drive, "points", [(0, 0), (90, 0.25)]),
        (Drive, "points", [(5, 0), (100, 0)]),
        (Drive, "points", [(0, 0), None]),
        (Drive, "points", [(0, 0)] * (MAX_POINTS + 1)),
        (Load, "kind", "R1"),
        (Load, "current_a", -1),
        (Load, "resistance_ohm", False),
        (Load, "capacitance_f", float("inf")),
        (Load, "inductance_h", 0),
    ],
)
def test_reject_untrusted_inputs_before_summary_preview_and_compilation(spec, field, value):
    data = {field: value}
    with pytest.raises(DesignError):
        spec.from_data(data)
    raw = spec(**data)
    for action in (raw.validate, raw.data, raw.summary):
        with pytest.raises(DesignError):
            action()
    if spec is Drive:
        with pytest.raises(DesignError):
            raw.spice(40e-6)
        with pytest.raises(DesignError):
            raw.samples([0])


def test_invalid_or_excessive_time_ranges():
    with pytest.raises(DesignError):
        Drive.from_data(dict(unexpected=4))
    with pytest.raises(DesignError):
        Load.from_data(None)
    for stop in ("0.1\n.end", -1, 0, True, float("inf"), 1e6):
        with pytest.raises(DesignError):
            Drive().spice(stop)
    with pytest.raises(DesignError):
        Drive().samples([0, float("nan")])
    with pytest.raises(DesignError):
        Drive().preview_times(40e-6, 10**9)
    with pytest.raises(DesignError, match="时间精度"):
        Drive(frequency_hz=0.001, edge_s=1e-15).validate()


def test_dc_sine_and_linear_shapes_use_their_declared_amplitudes():
    base = Drive("dc", frequency_hz=1, offset=-1, amplitude=4)
    t = [0, 0.25, 0.5, 0.75, 1]
    np.testing.assert_array_equal(base.samples(t), [3] * 5)
    sine = replace(base, shape="sine", phase_deg=90)
    np.testing.assert_allclose(sine.samples(t), [3, -1, -5, -1, 3])
    tri = replace(base, shape="triangle")
    np.testing.assert_allclose(tri.samples(t), [-1, 1, 3, 1, -1])
    saw = replace(base, shape="saw", edge_s=0.5)
    np.testing.assert_allclose(saw.samples([0, 0.45, 0.9, 0.95, 1]), [-1, 1, 3, 1, -1])
    assert saw.notes()
    np.testing.assert_array_equal(tri.samples([0, 1e6 + 0.25, 1e6 + 0.5]), [-1, 1, 3])


@pytest.mark.parametrize("shape", sorted(SHAPES.keys() - {"dc"}))
def test_phase_advance_and_lag_for_every_periodic_shape(shape):
    source = Drive(shape, frequency_hz=2, edge_s=0.01, points=((0, 0.3), (37, 1), (100, 0.3)))
    t = np.linspace(0, 1.5, 1001)
    for angle in (-90, 45, 720, 765):
        moved = replace(source, phase_deg=angle)
        np.testing.assert_allclose(
            moved.samples(t), source.samples(t + angle / (360 * source.frequency_hz)), atol=1e-11
        )


@pytest.mark.parametrize("duty", [0, 0.001, 21.5, 50, 99.999, 100])
def test_limited_edges_preserve_duty_at_half_amplitude_and_narrow_pulse_preview(duty):
    drive = Drive(frequency_hz=1e9, amplitude=1, duty_pct=duty, edge_s=1e-6)
    t = drive.preview_times(1e-9, 10)
    y = drive.samples(t)
    assert np.all(np.diff(t) > 0)
    if duty in (0, 100):
        assert np.all(y == duty / 100) and "PWL" not in drive.spice(4e-9)
    else:
        assert drive.notes() and y.max() == 1 and y.min() == 0
        crossings = np.flatnonzero((y[1:] >= 0.5) != (y[:-1] >= 0.5))
        half = t[crossings] + (0.5 - y[crossings]) * np.diff(t)[crossings] / np.diff(y)[crossings]
        assert len(half) == 2
        assert (half[1] - half[0]) * drive.frequency_hz * 100 == pytest.approx(duty, abs=1e-10)


def test_custom_seam_is_explicit_and_interior_vertices_are_unchanged():
    d = Drive("custom", frequency_hz=1, edge_s=0.2, points=((0, 0.25), (50, 0), (100, 1)), amplitude=4)
    assert d.notes()
    np.testing.assert_allclose(d.samples([0, 0.5, 0.95, 1, 1.5, 1.95, 2]), [1, 0, 4, 1, 0, 4, 1])
    card = d.spice(3.75)
    assert card.isascii() and "PWL(" in card
    assert all(line.startswith("+ ") for line in card.splitlines()[1:])


def test_very_narrow_pulses_never_report_zero_edges_or_full_duty():
    d = Drive(frequency_hz=1e10, duty_pct=1e-6)
    assert "5e-19 s" in d.notes()[0]
    assert "99.999999%" in replace(d, duty_pct=99.999999).summary()


@pytest.mark.parametrize(
    "source",
    [
        Drive("dc", offset=-0.7),
        Drive("sine", phase_deg=-77, amplitude=2.5, offset=-1.5),
        Drive("triangle", kind="current", amplitude=0.004, phase_deg=39),
        Drive("square", duty_pct=37, phase_deg=-122, offset=-1.2),
        Drive("square", frequency_hz=1e9, duty_pct=0.01, phase_deg=12),
        Drive("saw", phase_deg=0, offset=-0.3),
        Drive("custom", phase_deg=12, points=((0, 0.3), (40, 0.1), (70, 1), (100, 0.2))),
    ],
)
def test_ngspice_matches_preview_at_its_actual_adaptive_samples(source):
    try:
        find_engine()
    except DesignError:
        pytest.skip("install ngspice or set SIMULFORM_NGSPICE")
    stop = 4 / source.frequency_hz
    step = fmt(stop / 1600)
    # Either an ideal voltage drive or an injected current in a one-ohm shunt.
    pin = "Vdrive raw 0 " if source.kind == "voltage" else "Idrive 0 raw "
    deck = "\n".join(
        [
            "Pad stimulus check",
            pin + source.spice(stop),
            "Rtest raw 0 1",
            ".save v(raw)",
            f".tran {step} {fmt(stop)} 0 {step}",
            ".end",
            "",
        ]
    )
    data, _, warnings = solve_encoded(deck)
    assert not warnings
    t = data["time"]
    assert t[-1] >= stop * (1 - 1e-8)
    np.testing.assert_allclose(data["v(raw)"], source.samples(t), atol=1e-9, rtol=1e-10)
