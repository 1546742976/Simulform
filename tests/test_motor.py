import numpy as np
import pytest

from simulform.board import DesignError
from simulform.signals.lab import recipe, run_lab
from simulform.signals.ngspice import find_engine


def run(name, **opts):
    try:
        find_engine()
    except DesignError:
        pytest.skip("requires ngspice")
    p = recipe(name)
    p["config"]["params"].update(opts)
    return run_lab(p)


def test_dead_time_and_load():
    normal = run("pwm")
    ref = normal.info["measurements"]
    fine = run("pwm", steps=240, precision="power_fine").info["measurements"]
    assert abs(ref["gap_s"] - 340e-9) < 1.0e-13
    assert ref["cross_current_a"] < 1e-6 and 3 < ref["peak_bus_a"] < 4
    assert ref["ripple_a"] == pytest.approx(12 / (4 * 2e4 * 2e-4), rel=0.04)
    assert ref["ripple_a"] == pytest.approx(fine["ripple_a"], rel=0.001)
    assert ref["last_mean_a"] == pytest.approx(fine["last_mean_a"], rel=0.001)
    fault = run("pwm", dead=50e-9)
    met = fault.info["measurements"]
    assert met["overlap_s"] == pytest.approx(110e-9)
    assert met["cross_current_a"] == pytest.approx(12 / (0.06 + 2 * 0.025), rel=0.01)
    assert not fault.info["checks"]["nonoverlap"] and not fault.info["checks"]["bus_peak"]
    assert run("pwm", l=0.0004).info["measurements"]["ripple_a"] < 0.55 * ref["ripple_a"]
    with pytest.raises(DesignError):
        run("pwm", dead=0.002)


def test_three_phase_current(tmp_path):
    a = run("threephase", cycles=20)
    b = run("threephase", cycles=20, emf=2.0)
    assert len(a.events) == 20 * 6
    for c in a, b:
        assert c.info["measurements"]["star_error_a"] < 1.0e-4
        assert c.info["checks"]["nonoverlap"]
    assert b.info["measurements"]["coil_rms_a"] < 0.8 * a.info["measurements"]["coil_rms_a"]
    assert a.export(tmp_path).is_file()


def test_three_phase_back_emf_starts_after_the_idle_carrier(monkeypatch):
    from simulform.signals import motor

    solve = motor.tran

    def observe_emf(body, probes, *args, **kwargs):
        return solve(body, probes + [f"V(E{leg},STAR)" for leg in "ABC"], *args, **kwargs)

    monkeypatch.setattr(motor, "tran", observe_emf)
    c = run("threephase", cycles=20, emf=10.0, electric=1000, freq=20000, edge=40e-9)
    start = 1 / 20000
    idle = c.x < start
    active = c.x >= start + 40e-9
    for k, leg in enumerate("ABC"):
        current = c.values[f"I(L{leg})"]
        emf = c.values[f"V(E{leg},STAR)"]
        assert np.max(abs(current[idle])) < 1e-6
        assert np.max(abs(emf[idle])) < 1e-6
        angle = 2 * np.pi * (1000 * (c.x[active] - start) - k / 3)
        np.testing.assert_allclose(emf[active], 10 * np.sin(angle), atol=1e-7)
    assert c.info["measurements"]["star_error_a"] < 1e-4


@pytest.mark.parametrize(("acq_ns", "settled"), [(10.0, False), (69.7, False), (70.0, True)])
def test_adc_records_held_voltage_and_resolves_half_lsb(acq_ns, settled):
    acq = acq_ns * 1e-9
    c = run("adc", count=2, amplitude=0, bias=0.825, acq=acq)
    sample = c.events[0]
    t = sample["time_s"]
    held = float(np.interp(t + 1e-9, c.x, c.values["V(HOLD)"]))
    assert sample["held_v"] == pytest.approx(held, abs=1e-7)
    assert sample["adc"] == int(held / 3.3 * 4096)
    initial = c.values["V(HOLD)"][0]
    tau = (220 + 200) * 20e-12
    target = 1.65 + (initial - 1.65) * np.exp(-acq / tau)
    assert held == pytest.approx(target, abs=0.2 * 3.3 / 4096)
    assert c.info["checks"]["settled"] is settled


def test_adc_settling_sampling_and_rails(tmp_path):
    a = run("adc")
    assert len(a.events) == 100 and all(a.info["checks"].values())
    assert a.info["measurements"]["lsb_v"] == pytest.approx(3.3 / 4096)
    assert a.info["measurements"]["peak_error_lsb"] < 0.09
    assert a.export(tmp_path).is_file()
    assert a.info["measurements"]["peak_error_lsb"] == pytest.approx(
        run("adc", steps=160).info["measurements"]["peak_error_lsb"], abs=0.01
    )
    assert run("adc", acq=10e-9).info["measurements"]["bad_samples"] > 95
    assert not run("adc", rd=2.0e4).info["checks"]["settled"]
    saturated = run("adc", bias=1.4)
    assert not saturated.info["checks"]["range"] and max(saturated.values["ADC"]) == 4095
    slow = run("adc", fs=1500, count=8)
    assert not slow.info["checks"]["nyquist"] and slow.info["measurements"]["alias_hz"] == pytest.approx(
        500
    )
