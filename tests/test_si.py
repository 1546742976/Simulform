"""High-speed interconnect checks independent of the presentation layer."""

from __future__ import annotations

import json
from pathlib import Path

import numpy as np
import pytest

from simulform.board import DesignError
from simulform.project import Project
from simulform.signals.circuit import Analysis, Experiment, Stimulus, simulate
from simulform.signals.eye import opening, pattern
from simulform.signals.field import C0
from simulform.signals.lab import recipe, run_lab
from simulform.signals.ngspice import find_engine
from simulform.signals.si import MODELS, fold
from simulform.signals.si_channel import Line, from_route, loaded_line
from simulform.signals.si_geometry import _between, geometry
from simulform.signals.si_step import propagate
from simulform.signals.touchstone import Network, attach_network, write_network

SDA = {"source": "U1.8", "destination": "J4.4"}
SCL = {"source": "U1.7", "destination": "J4.3"}


def solve(model, *, project=None, routes=None, network=None, **values):
    data = recipe(model)
    data["config"]["params"].update(values)
    if routes:
        data["routes"] = routes
    if network:
        data["network"] = network
    return run_lab(data, project)


@pytest.mark.parametrize(
    "load,gamma,voltage,amps",
    [
        ("match", 0.0, 0.5, 0.01),
        ("open", 1.0, 1.0, 0.0),
        ("short", -1.0, 0.0, 0.02),
        ("resistor", 1 / 3, 2 / 3, 1 / 150),
    ],
)
def test_first_echo_and_dc(load, gamma, voltage, amps):
    c = solve("tdr", load=load)
    m = c.info["measurements"]
    assert m["delay_s"] == pytest.approx(0.3 / C0, rel=1e-12, abs=1e-18)
    assert m["load_gamma"] == pytest.approx(gamma)
    assert m["launch_z_ohm"] == pytest.approx(50)
    assert m["peak_reflected_v"] == pytest.approx(0.5 * abs(gamma))
    assert c.values["V(RX)"][-1] == pytest.approx(voltage)
    assert c.values["I(RX)"][-1] == pytest.approx(amps)
    assert c.values["I(TX)"][-1] == pytest.approx(amps)
    assert c.info["channel_response"]["gain_real"][0] == pytest.approx(voltage)
    assert c.info["channel_response"]["reflection_real"][0] == pytest.approx(gamma)
    if gamma:
        assert m["first_return_s"] == pytest.approx(0.6 / C0, abs=1e-18)
        assert c.events[1]["reflected_v"] == pytest.approx(0.5 * gamma)
    else:
        assert m["first_return_s"] is None and len(c.events) == 1


def test_multiple_joints_and_echo_resolution():
    first = dict(kind="trace", length_mm=10.0, z0=50.0, delay_s=1e-10, r_ohm=0.001)
    path = {"sections": [first, first, dict(first, r_ohm=0.002), dict(first, delay_s=2e-10)]}
    chain = from_route(path)
    assert len(chain) == 3
    assert chain[0].length == pytest.approx(0.02)
    assert chain[0].resistance == pytest.approx(0.002)
    # Source and load are matched to their adjacent lines. Only the
    # 50→75 ohm interface sends a backwards wave of 0.5*(25/125).
    stack = [Line(50, 1e-9, 0.15), Line(75, 0.4e-9, 0.06)]
    w = propagate(stack, 50.0, 75.0, 8e-9)
    reflected = w.events[w.events[:, 5] != 0]
    assert reflected.shape == (1, 6)
    assert reflected[0, 0] == pytest.approx(2e-9, abs=1e-18)
    assert reflected[0, 5] == pytest.approx(0.1)
    assert w.events[1, 2] == pytest.approx(0.6)
    # Extra 1 ohm via between sections is included once.
    stack.insert(1, Line(0.0, 0.0, 0.0, 1.0))
    w = propagate(stack, 50.0, 75.0, 8e-9)
    assert w.events[1, 2] == pytest.approx(75 / 126)
    assert w.events[2, 5] == pytest.approx(0.5 * 26 / 126)
    c = solve("tdr", edge=5e-9)
    assert not c.info["checks"]["edge_resolved"] and c.info["measurements"]["launch_z_ohm"] is None


@pytest.mark.parametrize("rs,z,rl", [(50, 50, 50), (30, 62, 150), (70, 60, 1000), (50, 50, 0.01)])
def test_tdr_independent_ngspice(rs, z, rl):
    try:
        find_engine()
    except DesignError:
        pytest.skip("ngspice required")
    c = solve("tdr", load="resistor", rs=rs, z0=z, rl=rl)
    m = c.info["measurements"]
    start = c.info["focus"][0] - m["edge_s"] / 2
    fixture = Experiment(
        "TDR 校准",
        f"V1 SRC 0 @source\nRs SRC TX {rs}\nT1 TX 0 RX 0 Z0={z} TD={m['delay_s']:.16e}\nRl RX 0 {rl}",
        ["V(TX)", "V(RX)", "I(Rl)"],
        Analysis(duration=float(c.x[-1]), step=1e-12, profile="cable_fine"),
        Stimulus(high=1, delay=start, edge=m["edge_s"]),
    )
    reference = simulate(fixture)
    for key, probe, limit in (("V(TX)", "V(TX)", 5e-4), ("V(RX)", "V(RX)", 5e-4), ("I(RX)", "I(Rl)", 2e-6)):
        discrepancy = np.interp(reference.x, c.x, c.values[key]) - reference.values[probe]
        assert abs(discrepancy).max() < limit


def test_cross_section_and_matched_homogeneous_reference():
    # Cohn thin-strip values, as tabulated in FYSA docs/validation.md.
    c = solve(
        "xtalk",
        geometry="stripline",
        width_mm=0.4,
        gap_mm=0.1,
        height_mm=0.5,
        upper_mm=0.5,
        er=3.5,
        copper_um=0,
        resolution=40,
        termination="geometric",
    )
    m = c.info["measurements"]
    assert m["even_ohm"] == pytest.approx(75.581, rel=0.005)
    assert m["odd_ohm"] == pytest.approx(40.646, rel=0.005)
    assert m["even_delay_s"] == pytest.approx(m["odd_delay_s"], abs=1e-18)
    assert m["fext_peak_v"] < 1e-10
    weak = solve("xtalk", geometry="stripline", termination="geometric").info["measurements"]
    kb = (weak["coupling_l"] + weak["coupling_c"]) / 4
    assert weak["next_peak_v"] == pytest.approx(0.5 * kb, rel=0.01)
    assert weak["fext_peak_v"] < 1e-10


def test_coupling_spacing_skew_sign_and_convergence():
    a, b = solve("xtalk"), solve("xtalk", gap_mm=0.6)
    fine = solve("xtalk", resolution=36)
    assert a.info["checks"]["next"] and not a.info["checks"]["fext"]
    assert all(b.info["checks"].values())
    for k in ("next_peak_v", "fext_peak_v"):
        assert b.info["measurements"][k] < a.info["measurements"][k] / 3
        assert fine.info["measurements"][k] == pytest.approx(a.info["measurements"][k], rel=0.01)
    zero = solve("skew", skew=0)
    assert zero.info["measurements"]["common_peak_v"] < 1e-10
    assert zero.info["measurements"]["rx_skew_s"] == pytest.approx(0, abs=1e-15)
    for skew in (-60e-12, 60e-12):
        q = solve("skew", skew=skew, budget=50e-12)
        assert q.info["measurements"]["rx_skew_s"] == pytest.approx(skew, abs=1e-13)
        assert not q.info["checks"]["skew"] and q.info["checks"]["single_transition"]


def test_unequal_routes_and_receiver_sign(tmp_path):
    p = Project.create()
    d = recipe("skew")
    d["config"]["params"].update(skew=0)
    d["routes"] = {"P": SDA, "N": SCL}
    p.analysis["experiments"] = [d]
    file = tmp_path / "高速网络.sform"
    p.save(file)
    loaded = Project.load(file)
    c = run_lab(loaded.analysis["experiments"][0], loaded)
    m = c.info["measurements"]
    assert m["n_sections"] == 2 and m["coupled_length_mm"] == pytest.approx(9.94, abs=1e-4)
    assert -3e-12 < m["rx_skew_s"] < -2e-12
    swapped = solve("skew", project=p, routes={"P": SCL, "N": SDA}, skew=0)
    assert swapped.info["measurements"]["rx_skew_s"] == pytest.approx(-m["rx_skew_s"], abs=5e-15)
    for key, mode in (("single", "PCB 双线"), ("coupled", "PCB 耦合线")):
        eye = solve("pcie", project=p, routes=d["routes"], pair_mode=key)
        assert eye.info["measurements"]["channel"] == mode
        assert eye.info["measurements"]["peak_common_v"] > 0
    single = solve("eye", project=p, routes={"LINE": SDA})
    assert single.info["measurements"]["delay_s"] == pytest.approx(
        single.info["routes"]["LINE"]["delay_s"], abs=1e-18
    )
    assert all("π 型" not in line for line in single.info["warnings"])
    with pytest.raises(DesignError, match="P"):
        solve("xtalk", project=p, routes={"P": SCL})
    with pytest.raises(DesignError, match="不同"):
        solve("pcie", project=p, routes={"P": SDA, "N": SDA})
    with pytest.raises(DesignError, match="平行直段"):
        solve("xtalk", project=p, routes={"P": SDA, "N": dict(source="J4.3", destination="U1.7")})


def test_coupled_boundaries_preserve_every_via_once():
    trace = dict(kind="trace", length_mm=2.0, z0=50.0, delay_s=12e-12, r_ohm=0.005)
    via = dict(kind="via", length_mm=0.2, r_ohm=0.001)
    path = {"sections": [via, trace, via, trace, via]}
    # The second trace is coupled. Its entry barrel belongs to the end of
    # the first lead. Its exit barrel forms a lead of length zero.
    a = list(_between(path, 0.0, 2.0))
    b = list(_between(path, 4.0, 4.0))
    assert [x.resistance for x in a] == [0.001, 0.005, 0.001]
    assert [x.resistance for x in b] == [0.001]


def test_periods_and_exact_matched_line():
    for key, count in (("prbs7", 127), ("prbs9", 511)):
        b = 2 * pattern(key) - 1
        corr = np.fft.ifft(abs(np.fft.fft(b)) ** 2).real
        assert len(b) == count and corr[0] == pytest.approx(count)
        assert np.allclose(corr[1:], -1.0)
    f = np.linspace(0.0, 2e9, 257)
    line = Line(50.0, 1e-9, 0.15)
    near, far = loaded_line(f, [line], 50.0, 50.0, 0.0, 0.0)
    assert np.allclose(near, 0.5, rtol=1e-12)
    assert np.max(abs(far - 0.5 * np.exp(-2j * np.pi * f * 1e-9))) < 1e-12
    # With no losses and known jitter, opening loss should equal the
    # peak-to-peak edge displacement.
    clean = dict(ac_loss=0.0, rdc=0.0, tan_d=0.0, rj=0.0, sj=0.0)
    c = solve("eye", **clean)
    assert c.info["eye"]["height_v"] == pytest.approx(1.0, abs=1e-6)
    assert c.info["eye"]["width_ui"] == pytest.approx(1.0, abs=0.001)
    jitter = solve("eye", **dict(clean, sj=0.3e-9))
    assert jitter.info["eye"]["width_ui"] == pytest.approx(0.7, abs=0.001)
    assert jitter.info["measurements"]["jitter_pp_s"] == pytest.approx(0.3e-9, abs=1e-12)
    slow = solve("eye", length_mm=1500)
    assert slow.info["eye"]["height_v"] < 0.7 and slow.info["measurements"]["spread_v"] > 0.1


@pytest.mark.parametrize(
    "key,rate",
    [("eye", 1e9), ("usb", 480e6), ("ethernet", 1.25e9), ("ddr", 3.2e9), ("pcie", 8e9), ("hdmi", 6e9)],
)
def test_eye_ui_and_export(tmp_path, key, rate):
    c = solve(key)
    assert c.info["measurements"]["rate_bps"] == rate
    assert c.info["measurements"]["sample_errors"] == 0
    assert all(c.info["checks"].values())
    phase, rows = fold(c)
    assert rows.shape == (127, 97)
    assert (phase[0], phase[-1]) == (0.0, 2.0)
    assert np.allclose(rows[:-1, 48:], rows[1:, :49])
    assert np.allclose(rows[:, 24], [q["input_v"] for q in c.events])
    threshold = c.info["eye"]["threshold_v"]
    assert np.all((rows[:, 24] > threshold) == pattern("prbs7"))
    q = solve(key, samples=96)
    for field in ("eye_width_ui", "eye_height_v"):
        assert c.info["measurements"][field] == pytest.approx(q.info["measurements"][field], abs=0.003)
    assert c.export(tmp_path).is_file()
    data = json.loads((tmp_path / "capture.json").read_text("utf8"))
    assert data["info"]["eye"] == c.info["eye"]
    assert len(data["info"]["channel_response"]["gain_real"]) >= 257


def test_closed_and_invalid_eye():
    c = solve("eye", phase=2, min_width=0.8, min_height=0.8)
    assert not c.info["checks"]["eye"] and not c.info["checks"]["width"] and not c.info["checks"]["height"]
    assert c.info["measurements"]["sample_errors"] > 0
    for k in ("left_ui", "right_ui", "bottom_v", "top_v"):
        assert c.info["eye"][k] is None
    with pytest.raises(DesignError, match="抖动"):
        solve("eye", rj=1e-8)
    with pytest.raises(DesignError, match="边沿"):
        solve("eye", edge=1e-13)
    with pytest.raises(DesignError, match="传播时间"):
        solve("pcie", length_mm=10000)
    for model in MODELS:
        with pytest.raises(DesignError, match="取消"):
            run_lab(recipe(model), cancel=lambda: True)


def test_noise_jitter_repeatability_and_ringing():
    base = solve("eye", noise=0.15)
    repeated = solve("eye", noise=0.15)
    changed = solve("eye", noise=0.15, seed=29)
    for key in ("V(RX)", "V(SRC)"):
        assert np.array_equal(base.values[key], repeated.values[key])
        assert not np.array_equal(base.values[key], changed.values[key])
    assert base.info["checks"]["eye"] and not base.info["checks"]["timing"]
    assert base.info["measurements"]["unexpected_edges"] > 0
    assert np.allclose(base.values["V(LINE)"], base.values["I(RX)"] * 50)
    mismatched = solve("eye", rs=10, rl=500, edge=40e-12)
    assert mismatched.info["measurements"]["unexpected_edges"] > 0
    assert not mismatched.info["checks"]["eye"]


def test_eyes_count_a_single_knot_between_display_bins():
    # A high bit dips below threshold for only one sample. A regular grid
    # misses that dip when flight time is half a sample.
    c = solve("eye")
    e = c.info["eye"]
    e["origin_s"] = e["ui_s"] + c.x[1] / 2
    bits = np.array([1.0, 0.0])
    y = c.values["V(RX)"]
    y[:] = 1.0
    y[97:] = -1.0
    y[58] = -0.01
    _, m = opening(c, bits)
    assert not m["sample_errors"]
    assert 0.19 < e["left_ui"] < 0.21
    assert e["width_ui"] < 0.81


def test_known_two_and_four_port_lines(tmp_path):
    f = np.linspace(0, 30e9, 301)
    phase = np.exp(-2j * np.pi * f * 0.45e-9)
    v = dict(
        ac_loss=0.0,
        rdc=0.0,
        tan_d=0.0,
        rj=0.0,
        sj=0.0,
        length_mm=0.45e-9 * C0 * 1000 / 2,
        er_eff=4,
        z0=50,
        rs=45.0,
        rl=68.0,
    )
    direct = solve("eye", **v)
    s = np.zeros((len(f), 2, 2), complex)
    s[:, 1, 0] = s[:, 0, 1] = phase
    n = Network(f, s)
    p = write_network(tmp_path / "标准线.s2p", n)
    packet = attach_network(p)
    via = solve("eye", network=packet, **v)
    assert via.info["network"]["sha256"] == packet["sha256"]
    for k in ("V(RX)", "I(TX)"):
        assert np.max(abs(direct.values[k] - np.interp(direct.x, via.x, via.values[k]))) < 1e-8
    with pytest.raises(DesignError, match="重复计入"):
        solve("eye", network=packet, routes={"LINE": SDA}, project=Project.create())
    f4 = np.zeros((len(f), 4, 4), complex)
    f4[:, 0, 2] = f4[:, 2, 0] = phase
    f4[:, 1, 3] = f4[:, 3, 1] = phase
    full = Network(f, f4)
    for filename, net in [("双线.s4p", full), ("混模.ts", full.mixed([(0, 1), (2, 3)]))]:
        name = write_network(tmp_path / filename, net)
        a = solve("eye", network=attach_network(name), rs=100, rl=100, rj=0, sj=0)
        assert a.info["measurements"]["delay_s"] == pytest.approx(0.45e-9, abs=1e-16)
        assert a.info["eye"]["height_v"] == pytest.approx(1.0, abs=1e-5)
    for bad, match in ((Network(f, s * 3), "有源"), (Network(f, s * 0), "正向传输")):
        name = write_network(tmp_path / "invalid.s2p", bad)
        with pytest.raises(DesignError, match=match):
            solve("eye", network=attach_network(name))


def test_measured_forward_orientation_and_mixed_port_order(tmp_path):
    """Network direction must follow the chosen wiring or the declared mode order."""
    f = np.linspace(0, 30e9, 301)
    phase = np.exp(-2j * np.pi * f * 0.45e-9)
    s = np.zeros((len(f), 4, 4), complex)
    s[:, 1, 0] = s[:, 3, 2] = 0.75 * phase
    s[:, 0, 1] = s[:, 2, 3] = 0.25 * phase
    net = Network(f, s)
    source = dict(rs=100, rl=100, rj=0, sj=0, pin_order="13")
    packet = attach_network(write_network(tmp_path / "alternate.s4p", net))
    c = solve("eye", network=packet, **source)
    assert c.info["network"]["ports"] == ["D1,3", "D2,4"]
    assert c.info["eye"]["height_v"] == pytest.approx(0.75, abs=1e-5)
    with pytest.raises(DesignError, match="正向传输"):
        solve("eye", network=packet, pin_order="12")
    swapped = net.to_order(("C1,3", "D2,4", "D1,3", "C2,4"))
    packet = attach_network(write_network(tmp_path / "swapped.ts", swapped))
    r = solve("eye", network=packet, **source)
    assert r.info["network"]["ports"] == ["D2,4", "D1,3"]
    assert r.info["eye"]["height_v"] == pytest.approx(0.25, abs=1e-5)
    # A differential-only projection hides a common-mode passivity error.
    swapped.s[:, 3, 0] = 1.00001 * phase
    packet = attach_network(write_network(tmp_path / "common.ts", swapped))
    r = solve("eye", network=packet, **source)
    assert r.info["checks"]["eye"] and not r.info["checks"]["passive"]
    assert r.info["network"]["nonpassive_points"] == len(f)


def test_measured_unequal_port_references_with_mismatch(tmp_path):
    # Build the exact power-wave S matrix of a line with two different
    # measurement references, independently of the channel loader.
    f = np.linspace(0, 30e9, 301)
    z1, z2, line, rs, rl = 43.0, 77.0, 64.0, 38.0, 96.0
    delay = 0.45e-9
    angle = 2 * np.pi * f * delay
    a = np.cos(angle)
    b = 1j * line * np.sin(angle)
    c = 1j * np.sin(angle) / line
    denominator = a * (z1 + z2) + b + c * z1 * z2
    s = np.zeros((len(f), 2, 2), complex)
    s[:, 0, 0] = (a * (z2 - z1) + b - c * z1 * z2) / denominator
    s[:, 1, 1] = (a * (z1 - z2) + b - c * z1 * z2) / denominator
    s[:, 0, 1] = s[:, 1, 0] = 2 * np.sqrt(z1 * z2) / denominator
    packet = attach_network(write_network(tmp_path / "unequal.ts", Network(f, s, [z1, z2])))
    q = solve("eye", network=packet, rs=rs, rl=rl, delay_override=delay)
    h = q.info["channel_response"]
    for freq in (0.0, 0.5e9):
        ref = int(np.searchsorted(f, freq))
        idx = h["frequency_hz"].index(freq)
        gain = complex(h["gain_real"][idx], h["gain_imag"][idx])
        gamma = complex(h["reflection_real"][idx], h["reflection_imag"][idx])
        expected = 1 / (a[ref] * (1 + rs / rl) + b[ref] / rl + rs * c[ref])
        assert gain == pytest.approx(expected, abs=1e-11)
        assert gamma == pytest.approx(2 * expected * (a[ref] + b[ref] / rl) - 1, abs=1e-11)


MEASURED = Path(
    ".work/upstream/FYSA/ExampleDesigns/Validation_FR4_Microstrip/reference/line_90ohm_step.s2p"
)


@pytest.mark.external
@pytest.mark.skipif(not MEASURED.exists(), reason="requires the FYSA measured reference fixture")
def test_measured_channel_no_renormalization():
    packet = attach_network(MEASURED)
    c = solve("eye", network=packet)
    assert c.info["network"]["calibration_line"] and c.info["network"]["z0_ohm"] is None
    assert "passive" not in c.info["checks"]
    assert "I(TX)" not in c.values
    # 0.5 GHz is an original measurement and the exact symbol Nyquist bin.
    raw = np.loadtxt(MEASURED, comments=("!", "#"))
    sample = raw[np.isclose(raw[:, 0], 0.5)][0]
    response = c.info["channel_response"]
    index = response["frequency_hz"].index(0.5e9)
    amp = complex(response["gain_real"][index], response["gain_imag"][index])
    assert 2 * amp == pytest.approx(complex(sample[3], sample[4]), abs=1e-12)
    assert c.info["eye"]["height_v"] == pytest.approx(0.984, abs=0.003)


def test_shipped_interconnect_projects(tmp_path):
    from simulform.signals.lab import cli

    root = Path("examples/highspeed")
    network = run_lab(recipe(str(root / "ideal-450ps.json")))
    assert network.info["measurements"]["delay_s"] == pytest.approx(450e-12, abs=1e-16)
    assert network.info["measurements"]["eye_height_v"] == pytest.approx(1.0, abs=1e-5)
    assert cli("project", tmp_path, root / "SF-01-highspeed.sform") == 0
    reports = sorted(tmp_path.glob("experiment-*/capture.json"))
    assert len(reports) == 14
    data = [json.loads(p.read_text("utf8"))["info"] for p in reports]
    assert not data[4]["checks"]["fext"] and data[5]["checks"]["fext"]
    assert not data[6]["checks"]["skew"]
    assert data[7]["eye"]["width_ui"] > 0.999
    assert data[8]["eye"]["width_ui"] == pytest.approx(0.7, abs=0.001)
    assert data[9]["measurements"]["sample_errors"] == 6
    assert all("routes" in info for info in data[10:])


@pytest.mark.external
@pytest.mark.parametrize(
    "filename,board",
    [("Loop0.epro2", "4 Charger pack"), ("Loop0_Charger_Board.PcbDoc", None)],
)
def test_loop0_interconnects(filename, board):
    """Same SDA/SCL geometry from the EasyEDA Pro and Altium projects."""
    from simulform.importer import read_board
    from simulform.scenario import Scenario
    from simulform.signals.route import add_provenance, extract

    path = Path(".work/boards") / filename
    if not path.is_file():
        pytest.skip("requires the original Loop0 PCB fixture")
    project = Project.create(read_board(path, board))
    cases = json.loads(Path("examples/loop0-cases.json").read_text("utf8"))
    project.cases = [Scenario.from_dict(x) for x in cases]
    p = extract(project, dict(source="U1.32", destination="U4.8"))
    n = extract(project, dict(source="U1.30", destination="U4.9"))
    assert p["delay_s"] == pytest.approx(84.0244e-12, abs=1e-15)
    assert p["uncovered_mm"] > 0.005
    params = MODELS["xtalk"].values()
    params["_routes"] = {"P": p, "N": n}
    pieces, _, _ = geometry(params, project, None)
    for attr, net in (("first", p), ("second", n)):
        chain = [getattr(q, attr) for q in pieces]
        assert sum(q.length for q in chain) * 1e3 == pytest.approx(net["length_mm"], abs=1e-7)
        assert sum(q.resistance for q in chain) == pytest.approx(net["r_ohm"], abs=1e-10)

    def check(name):
        m = MODELS[name]
        args = m.values()
        paths = {"LINE": p} if name in ("tdr", "eye") else {"P": p, "N": n}
        args["_routes"] = paths
        c = add_provenance(m.run(args, project, None), paths, name, args)
        assert not c.info["checks"]["return_" + next(iter(paths))]
        return c.info["measurements"]

    assert check("tdr")["peak_reflected_v"] == pytest.approx(0.639093, abs=1e-5)
    pair = check("xtalk")
    assert pair["coupled_length_mm"] == pytest.approx(11.5, abs=1e-4)
    assert pair["next_peak_v"] == pytest.approx(0.028342, abs=1e-5)
    assert pair["fext_peak_v"] == pytest.approx(0.018226, abs=1e-5)
    assert check("skew")["rx_skew_s"] == pytest.approx(67.5804e-12, abs=1e-14)
    assert check("eye")["eye_height_v"] == pytest.approx(0.992806, abs=1e-4)
    assert check("pcie")["eye_width_ui"] == pytest.approx(0.931992, abs=1e-4)
