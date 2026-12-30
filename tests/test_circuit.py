from __future__ import annotations

import json
import math
from pathlib import Path

import numpy as np
import pytest

from simulform.batch import solve_cases
from simulform.board import DesignError
from simulform.project import Project
from simulform.signals.bridge import candidates, local_circuit, loop_experiment, validate_mapping
from simulform.signals.capture import uniform_metrics
from simulform.signals.circuit import Analysis, Experiment, compile_net, import_cir, simulate
from simulform.signals.examples import EXAMPLES, example
from simulform.signals.ngspice import find_engine
from simulform.signals.report import thin
from simulform.signals.waves import Stimulus, number, samples_csv

try:
    find_engine()
    ENGINE = True
except DesignError:
    ENGINE = False
engine = pytest.mark.skipif(not ENGINE, reason="install ngspice or set SIMULFORM_NGSPICE")


def test_units_and_pwl(tmp_path):
    assert number("1.0e-3") == 0.001 and number("4.7kΩ") == 4700
    assert number("1µF") == 1e-6 and number("2.2meg") == 2.2e6
    assert number("2M") == 0.002
    f = tmp_path / "任意.csv"
    f.write_text("time_us,voltage_mV\n0,0\n1000,3300\n2000,0\n", "utf8")
    assert np.allclose(samples_csv(f), [(0, 0), (0.001, 3.3), (0.002, 0)])
    f.write_text("time_us,voltage_mV\n100,1\n100,2\n", "utf8")
    with pytest.raises(DesignError, match="递增"):
        samples_csv(f)
    t = np.array([0.0, 1.0e-8, 0.1, 0.2, 0.3, 1.0])
    m = uniform_metrics(t, t)
    assert m["mean"] == pytest.approx(0.5)
    assert m["rms"] == pytest.approx(1 / math.sqrt(3))
    assert m["rise_s"] == pytest.approx(0.8)
    x = np.linspace(0, 1.0, 10000)
    y = np.zeros_like(x)
    y[[128, 129]] = 4.0, -7.0
    assert {128, 129}.issubset(thin(x, y, 300))


@pytest.mark.parametrize(
    "entry",
    [
        ".control",
        ".include x",
        ".param f=1",
        "V2 1 0 1;hello",
        "X1 1 0 Bad",
        "V2 a 0 PULSE(1 2 $x)",
        "R2 IN 0 1k *text",
        "R1 b 0 0",
        "M1 d g 0 0 Missing",
    ],
)
def test_no_commands_or_missing_models(entry):
    e = example("step")
    e.circuit += "\n" + entry
    with pytest.raises(DesignError, match="第 4 行"):
        compile_net(e)


@engine
def test_lowpass_and_bias(tmp_path):
    q = simulate(example("divider"))
    assert q.values["V(OUT)"][0] == pytest.approx(2.5)
    assert q.values["I(R2)"][0] == pytest.approx(0.0025)
    assert q.values["I(V1)"][0] == pytest.approx(-0.0025)
    for name in ("step", "discharge"):
        e = example(name)
        r = simulate(e)
        v = np.interp(e.source.delay + 0.001, r.x, r.values["V(OUT)"])
        expected = 3.3 / math.e if name == "discharge" else 3.3 * (1 - 1 / math.e)
        assert abs(v - expected) < 1e-5
        finer = Experiment.from_data(e.data())
        finer.analysis.step /= 2
        again = simulate(finer)
        assert np.interp(e.source.delay + 0.001, again.x, again.values["V(OUT)"]) == pytest.approx(
            v, abs=1e-5
        )
    ac = example("lowpass")
    r = simulate(ac)
    assert r.stats()["V(OUT)"]["minus_3db_hz"] == pytest.approx(159.155, rel=0.001)
    ac.circuit = ac.circuit.replace(" 1k", " 2k")
    assert simulate(ac).stats()["V(OUT)"]["minus_3db_hz"] == pytest.approx(79.577, rel=0.001)
    r.export(tmp_path)
    assert (tmp_path / "solver.cir").exists()
    assert json.loads((tmp_path / "capture.json").read_text("utf8"))["samples"] > 100
    assert "V(OUT)" in (tmp_path / "signals.html").read_text("utf8")


@engine
def test_waves_and_sweep(tmp_path):
    for key in EXAMPLES:
        e = example(key)
        r = simulate(e)
        assert not any("Warning" in s for s in r.info["warnings"])
        r.export(tmp_path / key)
        assert (tmp_path / key / "waveforms.csv").is_file()
        s = r.stats()["V(IN)"] if "V(IN)" in r.values else {}
        if key in ("square", "sine", "triangle"):
            assert s["frequency_hz"] == pytest.approx(1000, rel=1e-5)
            assert s["duty_pct"] == pytest.approx(33.0 if key == "square" else 50.0, abs=0.02)
        if key == "sine":
            assert s["rms"] == pytest.approx(1 / math.sqrt(2), rel=0.0001)
        if key == "triangle":
            assert s["rms"] == pytest.approx(1 / math.sqrt(3), rel=0.0001)
        if key == "dc":
            assert s["rms"] == pytest.approx(3.3, abs=1e-12) and s["frequency_hz"] is None
        if key == "pwl":
            assert np.interp(0.00125, r.x, r.values["V(IN)"]) == pytest.approx(3.0)
        if key == "pulse":
            assert s["duty_pct"] == pytest.approx(12.5025, abs=0.01)
        if key == "mos":
            assert 1.1 < r.values["I(M1)"].max() < 1.21
        if key == "rlc":
            assert r.values["V(OUT)"].max() > 4.9


@engine
def test_logical_mapping_and_export(tmp_path):
    p = Project.create()
    e = local_circuit(p.board, {"R1": 1e3}, "ADC", "GND")
    assert validate_mapping(e, p)["mapping"]["IN"]["net"] == "ADC"
    runs = {}
    assert not solve_cases(p, [1], lambda i, r: runs.update({i: r}))
    net = loop_experiment(p, runs[1])
    z = simulate(net)
    assert z.values["V(POS,NEG)"][-1] == pytest.approx(runs[1].meta["loads"][0]["voltage_v"], abs=1e-6)
    p.case.loads[0].amps += 1
    with pytest.raises(DesignError):
        loop_experiment(p, runs[1])
    f = tmp_path / "分压.cir"
    f.write_text(
        "* example\nV1 in 0 DC 3.3\nR1 in out 1k\nR2 out 0 2k\n.op\n.save V(in,out) I(R2)\n.end\n",
        encoding="utf8",
    )
    exp = import_cir(f)
    assert simulate(exp).values["V(in,out)"][0] == pytest.approx(1.1)


@pytest.mark.external
@pytest.mark.skipif(not Path(".work/boards/Loop0.epro2").is_file(), reason="external boards")
@engine
def test_real_local_resistors():
    from simulform.importer import read_board

    direct = Project.create(read_board(".work/boards/Loop0.epro2", "4 Charger pack"))
    values = {p.ref: p.value for p in candidates(direct.board)}
    assert values["R4"] == 4870 and values["R5"] == 47000
    ad = read_board(".work/boards/Loop0_Charger_Board.PcbDoc")
    assert next(p for p in candidates(ad) if p.ref == "R4").value is None
    for board in (direct.board, ad):
        # Same explicit BOM values used for both imports.
        e = local_circuit(board, {r: values[r] for r in ("R4", "R5")}, "VBUS", "GND")
        e.source = Stimulus("dc", high=5.0)
        e.analysis = Analysis("op")
        out = simulate(e)
        assert out.values["V(N1)"][0] == pytest.approx(5 * 47000 / 51870)


def test_trace_alignment_and_report(tmp_path):
    from simulform.signals.capture import Capture
    from simulform.signals.compare import compare, read_trace

    f = tmp_path / "示波器.csv"
    f.write_text("time_ms,mV\n1,0\n2,1000\n3,2200\n4,3000\n", encoding="utf8")
    data = read_trace(f)
    ref = dict(data, probe="synthetic", channel="V(X)", gain=1.0, edge="rise", threshold=0.5)
    x = np.linspace(0.0, 0.003, 16)
    c = Capture("time", x, {"V(X)": x * 1000}, {"V(X)": "V"}, {"engine": "test"})
    compare(c, ref)
    metrics = c.info["comparison"]
    assert metrics["lag_s"] == pytest.approx(0.001)
    assert metrics["max_abs"] == pytest.approx(0.2)
    assert metrics["bias"] == pytest.approx(0.2 / 3)
    assert metrics["rms"] == pytest.approx(0.2 * np.sqrt(2 / 9))
    c.export(tmp_path)
    assert (tmp_path / "comparison.csv").is_file()
    assert "comparison.csv" in (tmp_path / "signals.html").read_text("utf8")
    with pytest.raises(DesignError, match="单位"):
        compare(c, dict(ref, unit="A"))
    with pytest.raises(DesignError, match="门限"):
        compare(c, dict(ref, threshold=4.0))
    f.write_text("time_ms,voltage_mA\n1,2\n2,3\n", encoding="utf8")
    with pytest.raises(DesignError):
        read_trace(f)


def test_title_and_mapping_check(tmp_path):
    f = tmp_path / "外部.cir"
    f.write_text(
        "RC low pass\nV1 x 0 AC 1\nR1 x y 1k\nC1 y 0 1u\n.temp 60\n.ac dec 50 1 1meg\n.end\n",
        encoding="utf8",
    )
    e = import_cir(f)
    assert e.analysis.temperature_c == 60 and e.probes == ["V(x)", "V(y)"]
    assert e.notes and "RC low pass" in e.notes[0]
    e.mapping = {"missing": ["J1.1"]}
    with pytest.raises(DesignError, match="不存在的节点"):
        compile_net(e)
    f.write_text("V1 x 0 1\nR1 x 0 50\n.end\n.op", encoding="utf8")
    with pytest.raises(DesignError, match=".end"):
        import_cir(f)


@pytest.mark.parametrize(
    ("device", "model"),
    [
        ("Dclamp out gnd lim", "D"),
        ("Qdriver out drive gnd lim", "NPN"),
        ("Mdriver out drive gnd gnd lim", "NMOS"),
        ("Sgate out gnd drive gnd lim", "SW"),
    ],
)
def test_model_device_on_first_line_is_not_a_title(tmp_path, device, model):
    source = tmp_path / "无标题.SP"
    source.write_text(f"{device}\nVbias drive 0 1\nRload out 0 10k\n.model LIM {model}\n.op\n.end")
    experiment = import_cir(source)
    assert experiment.circuit.splitlines()[0] == device
    assert not experiment.notes


@engine
@pytest.mark.parametrize("title", ["", "Diode clamp test circuit\n", "* Dclamp out gnd limiter\n"])
def test_clamp_round_trip_and_resistor_edit(tmp_path, title):
    from simulform.signals.lab import recipe, run_lab
    from simulform.signals.sweep import parameters, run_cases

    source = tmp_path / "外部 限幅.cir"
    source.write_text(
        title + "Dclamp out gnd limiter\nVcc in 0 5\nRseries in out 1k\n"
        ".model limiter D(is=1e-12 n=1)\n.save V(out) I(Rseries)\n.op\n.end\n",
        encoding="utf-8-sig",
    )
    original = source.read_bytes()
    project = Project.create()
    project.analysis["experiments"] = [recipe(source)]
    saved = tmp_path / "移动后" / "限幅.sform"
    project.save(saved)
    assert source.read_bytes() == original
    source.unlink()
    reopened = Project.load(saved)
    data = reopened.analysis["experiments"][0]
    assert data == project.analysis["experiments"][0]
    assert data["config"]["circuit"].startswith("Dclamp ")
    cases = run_cases(parameters(data)["Rseries"].vary(data, "1k,2k"), reopened)
    for case in cases:
        assert not case.error
        voltage = case.capture.values["V(out)"][0]
        assert 0.54 < voltage < 0.60
        assert case.capture.values["I(Rseries)"][0] == pytest.approx((5 - voltage) / case.value)
    assert cases[0].capture.values["V(out)"][0] > cases[1].capture.values["V(out)"][0]
    reopened.analysis["experiments"][0] = cases[1].data
    reopened.save(saved)
    edited = Project.load(saved)
    result = run_lab(edited.analysis["experiments"][0], edited)
    assert result.values["I(Rseries)"][0] == pytest.approx(cases[1].capture.values["I(Rseries)"][0])


def test_incremental_impedance_is_the_step_with_other_currents_held_fixed(tmp_path):
    from simulform.results import Run
    from simulform.signals.bridge import load_port

    p = Project.create()
    p.case.settings.thermal = False
    runs = {}

    def solve():
        assert not solve_cases(p, [1], lambda i, r: runs.update({i: r}))
        return runs[1]

    run = solve()
    run.save(tmp_path)
    restored = Run.load(tmp_path)
    for idx in (0, 1):
        branch = p.case.loads[idx]
        amps = branch.amps
        other = 1 - idx
        rp, rn, vp, vn = load_port(p, restored, idx)
        assert vp > 0 and vn > 0
        if idx == 1:
            assert (rp + rn) * 1e3 == pytest.approx(35.13918, abs=0.0001)
            assert (vp + vn) * 1e3 == pytest.approx(7.77190, abs=0.0001)
        step = loop_experiment(p, restored, idx)
        assert "VsharedP" in step.circuit and "VsharedN" in step.circuit
        assert validate_mapping(step, p)["mapping"]["POS"]["net"] == p.board.pad(branch.positive[0]).net
        if ENGINE:
            y = simulate(step).values["V(POS,NEG)"]
            assert y[0] == pytest.approx(p.case.source.volts - vp - vn, abs=2e-8)
            assert y[-1] == pytest.approx(run.meta["loads"][idx]["voltage_v"], abs=1e-7)
        for factor in (0, 0.25, 1.2):
            branch.amps = amps * factor
            r = solve()
            result = r.meta["loads"][idx]
            assert result["supply_drop_v"] == pytest.approx(vp + rp * branch.amps, abs=1e-10)
            assert result["return_drop_v"] == pytest.approx(vn + rn * branch.amps, abs=1e-10)
            assert r.meta["loads"][other]["amps"] == p.case.loads[other].amps
        branch.amps = amps
    with pytest.raises(DesignError, match="负载"):
        load_port(p, restored, -1)
    del restored.meta["port_resistance_ohm"]
    with pytest.raises(DesignError, match="重新计算"):
        loop_experiment(p, restored)
