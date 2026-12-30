"""Physical and application-level checks for the RF experiments."""

import csv
import json
from pathlib import Path

import numpy as np
import pytest

from simulform.board import DesignError
from simulform.project import Project
from simulform.signals.field import C0
from simulform.signals.lab import recipe, run_lab
from simulform.signals.rf import MODELS, rf_points
from simulform.signals.rf_circuits import butterworth, combine, series, shunt
from simulform.signals.rf_line import _material
from simulform.signals.rf_view import network_capture
from simulform.signals.route import extract
from simulform.signals.sweep import parameters, run_cases
from simulform.signals.touchstone import Network, attach_network, from_capture, read_network, write_network

SAMPLES = Path(__file__).resolve().parents[1] / "examples" / "rf"


def simulate(key, network=None, **params):
    return run_lab(dict(type=key, config=MODELS[key].config(params), network=network))


def test_butterworth_power_and_lossless_reciprocity():
    f = np.geomspace(1e6, 1e11, 501)
    net = butterworth(f, 1e9, 75)
    np.testing.assert_allclose(np.abs(net.s[:, 1, 0]) ** 2, 1 / (1 + (f / 1e9) ** 6), rtol=5e-14)
    np.testing.assert_allclose(net.s[:, 0, 1], net.s[:, 1, 0], atol=5e-16)
    np.testing.assert_allclose(np.sum(abs(net.s) ** 2, axis=1), 1, atol=1e-14)
    c = run_lab(recipe("touchstone"))
    m = c.info["measurements"]
    assert m["insertion_loss_db"] == pytest.approx(10 * np.log10(2))
    assert m["return_loss_db"] == pytest.approx(m["insertion_loss_db"])
    assert c.info["checks"]["passive"]
    assert c.info["visible"] == ["S11 幅值", "S21 幅值", "S11 相位", "S21 相位"]


def test_cascade_against_abcd_series_then_shunt():
    net = combine(series(20 + 30j, 50), shunt(0.03 + 0.002j, 50))
    z = 20 + 30j
    y = 0.03 + 0.002j
    den = 2 + z * y + z / 50 + y * 50
    expected = np.array([[z * y + z / 50 - y * 50, 2], [2, -z * y + z / 50 - y * 50]]) / den
    np.testing.assert_allclose(net, expected, atol=1e-14)


@pytest.mark.parametrize("method", ["positive", "negative"])
@pytest.mark.parametrize(
    ("r", "l", "c"), [(25, 0, 0), (50, 0, 0), (75, 0, 0), (20, 8e-9, 1.5e-12), (100, 7e-9, 4e-12)]
)
def test_automatic_l_match_for_real_and_reactive_loads(method, r, l, c):
    cap = simulate("rfmatch", method=method, r_load=r, l_load=l, c_load=c)
    m = cap.info["measurements"]
    assert cap.info["checks"]["matching"] and cap.info["checks"]["passive"]
    assert m["r_ohm"] == pytest.approx(50) and abs(m["x_ohm"]) < 1e-10
    assert m["load_power_w"] == pytest.approx(0.01)
    assert m["network_loss_w"] == 0 and m["reflected_power_w"] < 1e-26
    assert from_capture(cap).nports == 1 and "原负载 Γ" in cap.values
    if r == 25:
        assert m["shunt_at"] == "input"
        if method == "positive":
            assert m["series_kind"] == "L" and m["shunt_kind"] == "C"
            assert m["series_si"] == pytest.approx(25 / (2 * np.pi * 1e9), abs=1e-21)
            assert m["shunt_si"] == pytest.approx(0.02 / (2 * np.pi * 1e9), abs=1e-24)
        else:
            assert m["series_kind"] == "C" and m["shunt_kind"] == "L"


def test_manual_and_finite_q_match_conserve_power():
    manual = simulate(
        "rfmatch", method="manual", se_l=25 / (2 * np.pi * 1e9), pa_c=0.02 / (2 * np.pi * 1e9)
    )
    ideal = simulate("rfmatch")
    np.testing.assert_allclose(manual.values["S11"], ideal.values["S11"], atol=2e-15)
    unmatched = simulate("rfmatch", method="manual", se_kind="wire", pa_kind="open")
    np.testing.assert_allclose(unmatched.values["S11"], -1 / 3)
    assert not unmatched.info["checks"]["matching"]
    for quality in (5, 10, 100):
        cap = simulate("rfmatch", quality=quality)
        m = cap.info["measurements"]
        assert m["network_loss_w"] > 0
        assert m["network_loss_w"] + m["reflected_power_w"] + m["load_power_w"] == pytest.approx(0.01)


def test_reflection_file_as_load_references_and_invalid_inputs(tmp_path):
    f = np.linspace(1e8, 2e9, 20)
    n = Network(f, np.full((len(f), 1, 1), -0.5), 75)
    good = attach_network(write_network(tmp_path / "load", n))
    m = simulate("rfmatch", good, r_load=70).info["measurements"]
    assert m["original_gamma_abs"] == pytest.approx(1 / 3) and m["r_ohm"] == pytest.approx(50)
    bad = [
        ("s21", n),
        ("open", Network(f, np.ones_like(n.s))),
        ("active", Network(f, n.s * 3)),
        ("placeholder", Network(f, n.s, placeholder=True)),
        ("two-port", butterworth(f, 1e9, 50)),
    ]
    for name, s in bad:
        with pytest.raises(DesignError):
            simulate("rfmatch", attach_network(write_network(tmp_path / name, s)))
    with pytest.raises(DesignError, match="频带"):
        simulate("rfmatch", monitor=10e9)


def test_readings_avoid_invalid_infinite_numbers():
    n = Network([1, 2, 3, 4, 5], np.array([0, 1, -1, 1.25, -1 / 3])[:, None, None])
    c = network_capture(n, engine="test", monitor=2)
    m = c.info["measurements"]
    assert m["vswr"] is None and m["r_ohm"] is None and m["x_ohm"] is None
    assert m["nonpassive_points"] == 1 and not c.info["checks"]["passive"]
    assert m["peak_sigma_hz"] == 4 and m["max_singular_value"] == 1.25
    data = rf_points(c)
    np.testing.assert_allclose(data["vswr"], [1, np.nan, np.nan, np.nan, 2], equal_nan=True)
    np.testing.assert_allclose(data["r_ohm"], [50, np.nan, 0, -450, 25], equal_nan=True)
    assert np.isnan(data["return_loss_db"][0])
    json.dumps(c.info, allow_nan=False)


def test_group_delay_on_irregular_grid_with_null_and_isolated_point():
    f = np.array([1, 1.1, 1.4, 1.55, 1.6, 1.67, 1.9, 2.0]) * 1e9
    s = np.zeros((len(f), 2, 2), complex)
    s[:, 1, 0] = 0.8 * np.exp(-2j * np.pi * f * 0.6e-9)
    s[[3, 6], 1, 0] = 0
    c = network_capture(Network(f, s), engine="test", monitor=f[3], q=1)
    tau = rf_points(c)["group_delay_s"]
    assert np.isnan(tau[[3, 6, 7]]).all()
    np.testing.assert_allclose(tau[[0, 1, 2, 4, 5]], 0.6e-9, atol=1e-21)
    assert c.info["measurements"]["group_delay_s"] is None
    assert c.info["measurements"]["reciprocity_peak"] == pytest.approx(0.8)


def test_matched_line_delay_unequal_ports_and_deembedding(tmp_path):
    c = simulate("rfline", kind="ideal", er=4, loss="none", disp="off")
    tau = 0.06 * 2 / C0
    np.testing.assert_allclose(c.values["S21"], np.exp(-2j * np.pi * c.x * tau), atol=1e-14)
    np.testing.assert_allclose(c.values["S11"], 0, atol=1e-14)
    np.testing.assert_allclose(rf_points(c)["group_delay_s"], tau, atol=1e-20)
    assert c.info["measurements"]["line_phase_delay_s"] == pytest.approx(tau, abs=1e-21)
    packet = attach_network(write_network(tmp_path / "out.s2p", c))
    moved = simulate("touchstone", packet, delay_in=tau / 3, delay_out=2 * tau / 3)
    np.testing.assert_allclose(moved.values["S21"], 1, atol=1e-14)
    assert moved.info["checks"]["passive"]
    line = simulate("rfline", kind="ideal", er=4, loss="none", impedance=75, length_mm=C0 / 8e9 * 1000)
    assert line.info["measurements"]["r_ohm"] == pytest.approx(75**2 / 50)
    assert abs(line.info["measurements"]["x_ohm"]) < 1e-10


@pytest.mark.parametrize("kind", ["microstrip", "stripline", "field", "ideal"])
def test_line_positive_loss_passivity_reciprocity(kind):
    c = simulate("rfline", kind=kind)
    m = c.info["measurements"]
    assert m["propagation_loss_db"] > 0 and m["insertion_loss_db"] > 0
    assert np.all(abs(c.values["S11"]) ** 2 + abs(c.values["S21"]) ** 2 <= 1 + 1e-12)
    assert 25 < m["first_zc_real_ohm"] < 75
    assert c.info["checks"]["passive"]
    np.testing.assert_array_equal(c.values["S12"], c.values["S21"])
    np.testing.assert_array_equal(c.values["S11"], c.values["S22"])


def test_dielectric_dispersion_anchor_and_step_limit():
    v = MODELS["rfline"].values()
    er, df = _material(np.array([1e7, 1e9, 1e10]), v["er"], v)
    assert er[0] > er[1] > er[2]
    assert er[1] == pytest.approx(v["er"]) and df[1] == pytest.approx(v["tand"])
    off = simulate("rfline", width_mm=0.5, launch_mm=1.5, steps="off")
    on = simulate("rfline", width_mm=0.5, launch_mm=1.5, steps="auto")
    assert on.info["measurements"]["steps"] == 2
    assert off.info["measurements"]["steps"] == 0
    assert on.info["checks"]["passive"]
    assert abs(off.values["S21"][-1] - on.values["S21"][-1]) > 0.01
    assert simulate("rfline", width_mm=0.5, launch_mm=2).info["measurements"]["steps"] == 0
    with pytest.raises(DesignError):
        simulate("rfline", reference="trl")
    with pytest.raises(DesignError):
        simulate("rfline", kind="stripline", launch_mm=1.5)
    with pytest.raises(DesignError):
        simulate("rfline", start=1e9, stop=1e8)


def test_adding_high_points_keeps_the_existing_band_and_continuous_phase():
    # The geometric dispersion term reaches its limit here at ~19.34 GHz.
    v = dict(width_mm=2.941, h_mm=1.55, start=1e9)
    narrow = simulate("rfline", **v, stop=6e9, count=6)
    wider = simulate("rfline", **v, stop=30e9, count=30)
    assert any("几何色散频率上限" in s for s in wider.info["warnings"])
    for key in narrow.values:
        np.testing.assert_allclose(narrow.values[key], wider.values[key][:6], atol=1e-14)
    limit = 0.1 * C0 / (v["h_mm"] * 1e-3)
    c = simulate("rfline", width_mm=2.941, h_mm=1.55, start=limit - 1e4, stop=limit + 1e4, count=11)
    delays = rf_points(c)["group_delay_s"]
    assert np.all((delays > 1e-10) & (delays < 1e-9))


def test_known_line_delay_recovers_whole_turns_on_sparse_sweeps():
    params = dict(kind="ideal", loss="none", disp="off", length_mm=300, er=4, start=1e8, stop=6e9)
    sparse = simulate("rfline", count=11, **params)
    fine = simulate("rfline", count=591, **params)
    expected = 0.3 * 2 / C0
    assert "flight_s" not in fine.info["rf"]
    assert sparse.info["rf"]["flight_s"] == pytest.approx(expected, abs=1e-18)
    assert any("准静态传播相位" in w for w in sparse.info["warnings"])
    for c in (sparse, fine):
        np.testing.assert_allclose(rf_points(c)["group_delay_s"], expected, rtol=1e-11, atol=1e-20)
        assert c.info["measurements"]["group_delay_s"] == pytest.approx(expected, abs=1e-18)
    # A file alone lacks an independent length/propagation model.
    measured = network_capture(from_capture(sparse), engine="test", q=1)
    assert "flight_s" not in measured.info["rf"]


def test_real_reference_launch_with_no_step_explains_its_zero_weight():
    plain = simulate("rfline")
    disabled = simulate("rfline", launch_mm=2.0, steps="off")
    enabled = simulate("rfline", launch_mm=2.0)
    np.testing.assert_array_equal(plain.values["S21"], disabled.values["S21"])
    assert any("宽线宽度不影响结果" in s for s in disabled.info["warnings"])
    assert enabled.info["measurements"]["steps"] == 2
    assert np.max(abs(plain.values["S21"] - enabled.values["S21"])) > 0.01


def test_project_extraction_length_delay_and_manual_geometry_override():
    d = Project.create()
    spec = dict(source="U1.8", destination="J4.4")
    path = extract(d, spec)
    params = dict(length_mm=500, width_mm=20, kind="ideal", impedance=77, loss="none", disp="off")
    cap = run_lab(dict(type="rfline", config={"params": params}, routes={"LINE": spec}), d)
    m = cap.info["measurements"]
    assert m["line_length_m"] == pytest.approx(path["length_mm"] * 1e-3)
    assert m["line_phase_delay_s"] == pytest.approx(path["delay_s"], abs=1e-19)
    assert m["first_zc_real_ohm"] == pytest.approx(path["sections"][0]["z0"])
    assert m["propagation_loss_db"] == 0
    assert cap.info["routes"]["LINE"]["source"] == spec["source"]


def test_via_pi_network_is_inserted_once_per_barrel():
    d = Project.create()
    path = extract(d, dict(source="U1.8", destination="J4.4"))
    trace = path["sections"][0]
    via = dict(ident="V1", kind="via", r_ohm=0.01)
    path["via_count"] = 1
    model = MODELS["rfline"]
    v = {**model.values(dict(via_l=1e-9, via_c=2e-12, loss="copper")), "_routes": {"LINE": path}}
    path["sections"] = [trace, via, via, trace]
    split = model.run(v, d, None)
    path["sections"] = [trace, dict(via, r_ohm=0.02), trace]
    single = model.run(v, d, None)
    np.testing.assert_allclose(from_capture(split).s, from_capture(single).s, atol=1e-14)
    assert single.info["checks"]["passive"]
    v.update(via_l=0, via_c=0)
    dc = model.run(v, d, None)
    assert abs(single.values["S21"][-1] - dc.values["S21"][-1]) > 0.1


def test_shipped_mixed_and_single_ended_examples_equivalent():
    mixed = run_lab(recipe(str(SAMPLES / "mixed.ts")))
    pair = simulate("touchstone", attach_network(SAMPLES / "pair.s4p"), mode="mixed")
    np.testing.assert_allclose(from_capture(mixed).s, from_capture(pair).s, atol=2e-15)
    assert pair.info["measurements"]["group_delay_s"] == pytest.approx(255e-12, abs=1e-19)
    assert pair.info["smith"]["z0"] == 100
    f = pair.x
    expected = 0.95 * np.exp(-2j * np.pi * f * 255e-12) * np.cos(2 * np.pi * f * 5e-12)
    np.testing.assert_allclose(mixed.values["SDD21"], expected, atol=3e-15)


def test_local_output_exports_csv_smith_network_and_trl_limits(tmp_path):
    c = run_lab(recipe(str(SAMPLES / "lowpass.s2p")))
    report = c.export(tmp_path / "normal")
    assert report.is_file()
    assert (report.parent / "smith.svg").is_file()
    f = read_network(attach_network(report.parent / "network.s2p"))
    np.testing.assert_array_equal(f.s, from_capture(c).s)
    with (report.parent / "rf.csv").open(encoding="utf-8-sig", newline="") as file:
        rows = list(csv.DictReader(file))
    assert len(rows) == len(c.x)
    assert float(rows[99]["frequency_hz"]) == 1e9
    assert float(rows[99]["insertion_loss_db"]) == pytest.approx(10 * np.log10(2))
    trl = run_lab(recipe(str(SAMPLES / "fr4-step.json")))
    assert all(k not in trl.info for k in ("smith", "touchstone"))
    assert "passive" not in trl.info["checks"]
    assert "r_ohm" not in rf_points(trl)
    assert trl.info["measurements"]["steps"] == 2
    assert 45 < trl.info["measurements"]["trl_reference_r_ohm"] < 50
    out = trl.export(tmp_path / "trl").parent
    assert (out / "rf.csv").is_file() and not (out / "smith.svg").exists()
    assert not (out / "network.s2p").exists()


def _cases(data, key, values):
    before = json.dumps(data)
    cases = run_cases(parameters(data)[key].vary(data, values))
    assert json.dumps(data) == before
    assert all(not c.error and c.capture is not None for c in cases)
    assert all(c.data.get("network") is data.get("network") for c in cases)
    return [c.capture.info["measurements"] for c in cases]


def test_line_length_and_l_match_sweeps_report_physical_quantities():
    lines = _cases(recipe("rfline"), "length_mm", "30mm,60000µm,0.09m")
    assert [m["line_length_m"] for m in lines] == pytest.approx([0.03, 0.06, 0.09])
    for key in ("propagation_loss_db", "line_phase_delay_s"):
        assert [m[key] for m in lines] == pytest.approx([n * lines[0][key] for n in (1, 2, 3)], abs=1e-18)
    matches = _cases(recipe("rfmatch"), "r_load", "15,25,100")
    assert [m["shunt_at"] for m in matches] == ["input", "input", "load"]
    assert matches[2]["series_si"] == pytest.approx(2 * matches[1]["series_si"], abs=1e-18)
    source = recipe("rfmatch")
    source["network"] = attach_network(SAMPLES / "load.s1p")
    assert "r_load" not in parameters(source)
    powers = _cases(source, "power", "5mW,0.01W,20000µW")
    assert [m["load_power_w"] for m in powers] == pytest.approx([0.005, 0.01, 0.02])


def test_user_facing_rf_unit_variants_are_converted_exactly_once():
    standard = simulate("rfline")
    explicit = simulate(
        "rfline",
        start="10MHz",
        stop="6GHz",
        monitor="1000MHz",
        length_mm="0.06m",
        width_mm="1000um",
        h_mm="500µm",
        copper_um="0.035mm",
        rho="1.724e-8Ω·m",
        zref="0.05kΩ",
    )
    np.testing.assert_array_equal(standard.x, explicit.x)
    np.testing.assert_allclose(from_capture(standard).s, from_capture(explicit).s, atol=1e-14)


def test_sweep_uses_only_selected_ports_and_applies_deembedding_once():
    pair = recipe(str(SAMPLES / "pair.s4p"))
    assert "fc" not in parameters(pair)
    outputs = _cases(pair, "out_port", "2,3,4")
    assert [m["group_delay_s"] for m in outputs[:2]] == pytest.approx([40e-12, 250e-12], abs=1e-18)
    assert outputs[2]["group_delay_s"] is None and outputs[2]["insertion_loss_db"] is None
    pair["config"]["params"]["mode"] = "mixed"
    values = _cases(pair, "delay_in", "0,50ps,0.1ns")
    assert [m["group_delay_s"] for m in values] == pytest.approx([255e-12, 205e-12, 155e-12], abs=1e-18)
    assert [m["insertion_loss_db"] for m in values] == pytest.approx([values[0]["insertion_loss_db"]] * 3)


def test_stored_touchstone_reference_plane_keeps_known_turns_and_raw_angles(tmp_path):
    import base64

    from simulform.signals.sweep_results import overlay

    # S21 has 100 ps native delay, S12 has none. A 1 ns shift is a full
    # turn between samples. No individual complex sample can reveal it.
    path = tmp_path / "外部 通道.S2P"
    raw = ("# GHz S MA R 50\n" + "".join(f"{i} .1 0 .7 {-36 * i} .3 0 .2 0\n" for i in range(4))).encode()
    path.write_bytes(raw)
    design = Project.create()
    design.analysis["experiments"] = [recipe(path)]
    saved = tmp_path / "移到新目录" / "测试.sform"
    design.save(saved)
    assert path.read_bytes() == raw
    path.unlink()
    reopened = Project.load(saved)
    data = reopened.analysis["experiments"][0]
    assert base64.b64decode(data["network"]["data"]) == raw
    cases = run_cases(parameters(data)["delay_in"].vary(data, "0,-1ns,1ns"), reopened)
    for case in cases:
        assert not case.error
        c = case.capture
        expected = 100e-12 - case.value
        np.testing.assert_allclose(rf_points(c)["group_delay_s"], expected, atol=1e-21)
        assert c.info["measurements"]["group_delay_s"] == pytest.approx(expected, abs=1e-21)
        np.testing.assert_allclose(c.phase_degrees("S21"), -360 * c.x * expected, atol=1e-10)
        np.testing.assert_allclose(c.phase_degrees("S12"), 360 * c.x * case.value, atol=1e-10)
        np.testing.assert_allclose(c.phase_degrees("S11"), 720 * c.x * case.value, atol=1e-10)
        np.testing.assert_allclose(c.phase_degrees("S22"), 0, atol=1e-10)
        np.testing.assert_allclose(from_capture(c).s[0], [[0.1, 0.3], [0.7, 0.2]])
    for case, (y, unit) in zip(cases, overlay(cases, "S21 相位").lines.values(), strict=True):
        assert unit == "°"
        np.testing.assert_array_equal(y, case.capture.phase_degrees("S21"))
    assert data == design.analysis["experiments"][0]
    reopened.analysis["experiments"][0] = cases[1].data
    reopened.save(saved)
    edited = Project.load(saved)
    again = run_lab(edited.analysis["experiments"][0], edited)
    np.testing.assert_allclose(again.phase_degrees("S21"), [-396, -792, -1188], atol=1e-10)
    again.export(tmp_path / "result")
    with (tmp_path / "result" / "waveforms.csv").open(encoding="utf-8-sig") as f:
        raw_angles = [float(row["S21 deg"]) for row in csv.DictReader(f)]
    np.testing.assert_allclose(raw_angles, [-36, -72, -108], atol=1e-10)


def test_forward_only_file_adds_both_reference_shifts_once(tmp_path):
    path = tmp_path / "S12.s1p"
    path.write_text("# GHz S RI R 50\n1 .5 0\n2 .5 0\n3 .5 0")
    c = simulate("touchstone", attach_network(path), delay_in=0.25e-9, delay_out=0.75e-9)
    np.testing.assert_allclose(c.phase_degrees("S12"), [360, 720, 1080], atol=1e-10)
    np.testing.assert_allclose(rf_points(c)["group_delay_s"], -1e-9, atol=1e-21)
    assert "smith" not in c.info


def test_deembedding_preserves_initial_phase_branch_and_does_not_rotate_zero(tmp_path):
    path = tmp_path / "phase.s2p"
    path.write_text("# GHz S RI R 50\n" + "".join(f"{f} 0 0 -.5 0 0 0 0 0\n" for f in range(4)))
    c = simulate("touchstone", attach_network(path), delay_in=125e-12, delay_out=175e-12)
    np.testing.assert_allclose(c.phase_degrees("S21"), [288, 396, 504], atol=1e-10)
    np.testing.assert_array_equal(c.phase_degrees("S12"), [0, 0, 0])
    np.testing.assert_array_equal(c.phase_degrees("S11"), [0, 0, 0])


def test_cancellation_before_compute():
    for key in MODELS:
        with pytest.raises(DesignError, match="取消"):
            run_lab(recipe(key), cancel=lambda: True)
