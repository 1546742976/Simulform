"""Physical PCB stimulus, operating point and live cache contracts."""

from copy import deepcopy
from dataclasses import replace

import numpy as np
import pytest
from shapely import LineString

from simulform.board import DesignError
from simulform.project import Project
from simulform.signals import pad_transient
from simulform.signals.capture import uniform_metrics
from simulform.signals.ngspice import find_engine
from simulform.signals.pad_setup import KEY, Circuit, circuits, store
from simulform.signals.pad_stimulus import Drive, Load
from simulform.signals.pointwaves import Session, Spot


def pin(p, n, name):
    pad = p.board.pad(name)
    return Spot(n, pad, p.board.terminal_layer(pad), pad.pos)


def fixture(p, drive=None, load=None):
    a, b = (p.board.pad(k) for k in ("U1.8", "J4.4"))
    return Circuit(a.net, "GND").connect(a, drive or Drive()).connect(b, load or Load())


def pair(p):
    return [pin(p, 1, "U1.8"), pin(p, 2, "J4.4")]


@pytest.fixture
def engine():
    try:
        return find_engine()
    except DesignError as exc:
        pytest.skip(str(exc))


def test_pad_assignments_persist_but_do_not_change_dc_signature(tmp_path):
    p = Project.create()
    before = p.signature(p.index)
    c = fixture(p, Drive(shape="custom", points=((0, 0), (33, 0.86), (100, 0))))
    store(p, {c.net: c})
    assert p.signature(p.index) == before
    p.save(tmp_path / "自定义激励.sform")
    assert circuits(Project.load(p.path)) == {c.net: c}
    two = c.connect(p.board.pad("J4.4"), Drive())
    assert two.count == 3 and len(two.sources) == 2 and two.remove("J4.4", "source") == c
    with pytest.raises(DesignError, match="同|当前"):
        c.connect(p.board.pad("J4.3"), Load())
    cleared = c.remove("U1.8", "source").remove("J4.4", "load")
    store(p, {cleared.net: cleared})
    assert KEY not in p.analysis


def test_manual_config_values_and_pins_checked_before_simulation():
    p = Project.create()
    store(p, {"SDA": fixture(p)})
    raw = p.data()
    for key, value in (
        ("net", "SCL"),
        ("reference", "SDA"),
        ("sources", [{"pad": "U1.8", "drive": {"frequency_hz": "1k"}}]),
        ("source", "U1.7"),
        ("sources", [{"pad": "U1.8", "drive": {"shape": "square\n.end"}}]),
        ("physical", 1),
        ("physical", "true"),
        ("loads", [{"pad": "J4.3", "load": {}}]),
        ("loads", [{"pad": [], "load": {}}]),
        ("source", ""),
        ("loads", [None]),
    ):
        broken = deepcopy(raw)
        broken["analysis"][KEY]["nets"][0][key] = value
        with pytest.raises(DesignError):
            Project.from_data(broken)
    raw["analysis"][KEY]["nets"] *= 2
    with pytest.raises(DesignError, match="重复"):
        Project.from_data(raw)


def test_load_before_source_does_not_generate_a_demo_wave():
    p = Project.create()
    c = fixture(p).remove("U1.8", "source")
    store(p, {c.net: c})
    out = Session().solve(p, None, pair(p))
    assert all(not rd.curves and "添加信号源" in rd.reason for rd in out.values())


def test_real_source_and_load_with_interior_probe_match_circuit_laws(engine):
    p = Project.create()
    drive = Drive(frequency_hz=250e3, duty_pct=32, amplitude=1.8, offset=0.15)
    load = Load(resistance_ohm=220)
    store(p, {"SDA": fixture(p, drive, load)})
    points = pair(p)
    trace = next(t for t in p.board.traces if t.net == "SDA")
    xy = LineString(trace.points).interpolate(0.55, normalized=True).coords[0]
    points.append(Spot(3, trace, trace.layer, xy))
    out = Session().solve(p, None, points)
    cap = out[1].capture
    assert cap and all(rd.capture is cap for rd in out.values())
    assert cap.x[-1] == pytest.approx(16e-6)
    assert "J4.4" not in cap.info["spice"] and "SDA" not in cap.info["spice"]
    v, i, raw = out[1].curves
    assert raw.name == "设定电压" and raw.unit == "V"
    np.testing.assert_allclose(raw.values, drive.samples(v.time))
    u, j = out[2].curves
    vmid, iline = out[3].curves
    np.testing.assert_allclose(v.values + drive.resistance_ohm * i.values, drive.samples(v.time), atol=1e-8)
    np.testing.assert_allclose(u.values / load.resistance_ohm, j.values, atol=1e-11)
    assert iline.unit == "A" and vmid.unit == "V"
    assert v.at(5e-6) > vmid.at(5e-6) > u.at(5e-6)
    assert iline.at(5e-6) == pytest.approx(j.at(5e-6), rel=1e-6)
    metrics = uniform_metrics(u.time, u.values)
    assert metrics["frequency_hz"] == pytest.approx(drive.frequency_hz, rel=1e-5)
    assert metrics["duty_pct"] == pytest.approx(drive.duty_pct, abs=0.02)
    assert u.at(cap.info["focus"][0]) > u.at(cap.info["focus"][1]) + 1
    assert cap.info["response"]["2.load"]["mean_w"] == pytest.approx(
        metrics["rms"] ** 2 / load.resistance_ohm
    )


def test_dc_parallel_loads_share_one_source_and_constant_results(engine):
    p = Project.create()
    points = [pin(p, n + 1, k) for n, k in enumerate(["J1.1", "J2.1", "J3.1"])]
    drive = Drive(shape="dc", amplitude=5.0, resistance_ohm=0.1)
    c = Circuit("+5V", "GND").connect(points[0].obj, drive)
    for n in (1, 2):
        c = c.connect(points[n].obj, Load(resistance_ohm=n * 100.0))
    store(p, {c.net: c})
    out = Session().solve(p, None, points)
    v, i, _ = out[1].curves
    assert np.ptp(v.values) == 0 and uniform_metrics(v.time, v.values)["frequency_hz"] is None
    assert v.values[0] == pytest.approx(5.0 - 0.1 * i.values[0])
    assert i.values[0] == pytest.approx(sum(out[n].curves[1].values[0] for n in (2, 3)), rel=1e-7)
    assert out[2].curves[0].at(2e-6) > out[3].curves[0].at(2e-6)
    assert all(q.capture is out[1].capture for q in out.values())


@pytest.mark.parametrize("kind", ["resistor", "capacitor", "rc", "rl", "current"])
def test_current_source_and_terminations_obey_norton_balance(kind, engine):
    p = Project.create()
    drive = Drive(kind="current", shape="sine", amplitude=0.002, offset=0.004, resistance_ohm=1000.0)
    load = Load(kind=kind, resistance_ohm=120, capacitance_f=2e-9)
    store(p, {"SDA": fixture(p, drive, load)})
    out = Session().solve(p, None, pair(p))
    v, i, raw = out[1].curves
    assert raw.name == "设定电流" and raw.unit == "A"
    np.testing.assert_allclose(raw.values, drive.samples(v.time))
    np.testing.assert_allclose(i.values + v.values / drive.resistance_ohm, drive.samples(v.time), atol=1e-9)
    if kind == "current":
        np.testing.assert_allclose(out[2].curves[1].values, load.current_a, atol=1e-9)


def test_editing_only_recalculates_affected_net_and_reuses_copper(monkeypatch, engine):
    p = Project.create()
    a = fixture(p)
    b = Circuit("SCL", "GND").connect(p.board.pad("U1.7"), Drive(frequency_hz=40e3))
    points = [*pair(p), pin(p, 3, "J4.3")]
    worker = Session()
    calls = []
    build = pad_transient.build_network

    def watch(*args, **kwargs):
        calls.append(args[1].net)
        return build(*args, **kwargs)

    monkeypatch.setattr(pad_transient, "build_network", watch)
    store(p, {a.net: a, b.net: b})
    first = worker.solve(p, None, points)
    second = a.connect(p.board.pad("U1.8"), replace(a.drive, frequency_hz=700e3))
    store(p, {a.net: second, b.net: b})
    after = worker.solve(p, None, points)
    assert calls == ["SDA", "SCL"]
    assert after[1].capture is not first[1].capture
    assert after[2].capture is after[1].capture and after[2].capture
    assert after[3].capture is first[3].capture and after[3].capture
    assert after[1].capture.x[-1] == pytest.approx(4 / 700e3)
    second = replace(second, reference="")
    store(p, {a.net: second, b.net: b})
    worker.solve(p, None, points)
    assert calls == ["SDA", "SCL", "SDA"]
    with pytest.raises(DesignError, match="取消"):
        worker.solve(p, None, points, cancel=lambda: True)
