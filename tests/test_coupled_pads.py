"""Cross-check PCB multi-port simulation against KCL, KVL and a known copper coupon."""

import json
from copy import deepcopy
from dataclasses import replace
from pathlib import Path

import numpy as np
import pytest
import shapely as sh

from simulform.board import DesignError
from simulform.demo import reference_board, reference_case
from simulform.importer import open_design
from simulform.project import Project, read_cases
from simulform.signals import pad_transient
from simulform.signals.ngspice import find_engine
from simulform.signals.pad_deck import sweep
from simulform.signals.pad_setup import KEY, MAX_PORTS, Circuit, circuits, return_pad, store
from simulform.signals.pad_stimulus import Drive, Load
from simulform.signals.pointwaves import Session, Spot


@pytest.fixture
def engine():
    try:
        return find_engine()
    except DesignError as exc:
        pytest.skip(str(exc))


def points(board, *names):
    return [
        Spot(i, pad, board.terminal_layer(pad), pad.pos) for i, pad in enumerate(map(board.pad, names), 1)
    ]


def solve(project, circuits, spots, session=None):
    store(project, {c.net: c for c in circuits})
    result = (session or Session()).solve(project, None, spots)
    assert not [r.reason for r in result.values() if r.reason]
    assert set(result) == {s.number for s in spots}
    assert result[1].capture and all(r.capture is result[1].capture for r in result.values())
    return result


def values(out, n, channel):
    return out[n].selected(channel).values


def coupon():
    p = Project.create(reference_board())
    p.cases = [reference_case()]
    p.index = 0
    c = Circuit("+5V", "GND", physical=True)
    c = c.connect(p.board.pad("J1.1"), Drive(shape="dc", amplitude=5.0, resistance_ohm=0.1))
    c = c.connect(p.board.pad("J2.1"), Load(kind="current", current_a=2.0))
    return p, c, points(p.board, "J1.1", "J2.1", "J1.2", "J2.2")


def test_known_ten_milliohm_strips_are_in_series_with_the_two_amp_load(engine):
    p, c, spots = coupon()
    out = solve(p, [c], spots)
    cap = out[1].capture
    assert cap.info["physical"] and cap.info["reference"] == "J1.2"
    assert len(cap.x) == 2 and ".op" in cap.info["spice"]
    # 200 mV in the source resistor, 20 mV on each copper strip.
    for pin, name, expected in (
        (1, "端电压", 4.8),
        (2, "对基准电压", 4.78),
        (2, "回流压降", 0.02),
        (2, "端电压", 4.76),
        (2, "负载电流", 2),
        (3, "回流电流", -2),
        (4, "回流电流", 2),
        (4, "回流压降", 0.02),
    ):
        np.testing.assert_allclose(values(out, pin, name), expected, atol=1e-8)
    # An explicit shared negative lead bypasses only the return strip.
    common = c.with_return("J2.1", "load", "J1.2")
    out = solve(p, [common], spots)
    np.testing.assert_allclose(values(out, 2, "端电压"), 4.78)
    np.testing.assert_allclose(values(out, 4, "回流压降"), 0)


def test_two_contending_sources_and_both_loads_obey_kcl_in_both_directions(engine):
    p = Project.create()
    b = p.board
    spots = points(b, "J1.1", "J2.1", "J3.1", "C3.1", "J1.2", "J2.2", "J3.2", "C3.2")
    c = Circuit("+5V", "GND", physical=True)
    c = c.connect(spots[0].obj, Drive(shape="dc", amplitude=5, resistance_ohm=0.1))
    c = c.connect(spots[1].obj, Drive(shape="dc", amplitude=4.5, resistance_ohm=0.2))
    c = c.connect(spots[2].obj, Load(resistance_ohm=10))
    c = c.connect(spots[3].obj, Load(kind="current", current_a=0.4))
    previous = None
    for config in (c, replace(c, sources=c.sources[::-1])):
        out = solve(p, [config], spots)
        currents = [values(out, n, "源电流" if n <= 2 else "负载电流") for n in range(1, 5)]
        a, b, first, second = currents
        assert a.min() > 2 and b.max() < -1
        np.testing.assert_allclose(a + b, first + second, atol=1e-8)
        np.testing.assert_allclose(values(out, 1, "端电压") + a * 0.1, 5)
        np.testing.assert_allclose(values(out, 2, "端电压") + b * 0.2, 4.5)
        np.testing.assert_allclose(values(out, 3, "端电压"), first * 10)
        np.testing.assert_allclose(second, 0.4)
        for n, amps in enumerate(currents, 1):
            np.testing.assert_allclose(values(out, n + 4, "回流电流"), amps * (-1 if n <= 2 else 1))
            local = values(out, n, "对基准电压") - values(out, n + 4, "回流压降")
            np.testing.assert_allclose(values(out, n, "端电压"), local)
        info = out[1].capture.info
        assert any("J2.1" in note and "倒灌" in note for note in info["warnings"])
        assert info["port_response"]["source"]["J2.1"]["mean_w"] < 0
        if previous is not None:
            np.testing.assert_allclose(previous, currents, atol=1e-8)
        previous = currents


def test_custom_voltage_and_norton_source_share_time_and_preserve_their_own_settings(engine):
    p, c, spots = coupon()
    left, right = (s.obj for s in spots[:2])
    v = Drive(
        shape="custom",
        frequency_hz=12e3,
        amplitude=1.4,
        offset=1.0,
        phase_deg=71,
        points=((0, 0), (8, 1), (45, 0.7), (100, 0)),
        resistance_ohm=0.85,
    )
    i = Drive(
        kind="current",
        shape="sine",
        frequency_hz=71e3,
        amplitude=0.05,
        offset=0.1,
        phase_deg=-20,
        resistance_ohm=500,
    )
    c = c.connect(left, v).connect(right, i).connect(right, Load(resistance_ohm=20))
    c = c.connect(left, Load(resistance_ohm=40)).with_return(left.ident, "load", "J2.2")
    out = solve(p, [c], spots)
    t = out[1].capture.x
    assert t[-1] == pytest.approx(4 / v.frequency_hz)
    assert all(curve.time is t for r in out.values() for curve in r.curves)
    v1, v2 = (values(out, n, "端电压") for n in (1, 2))
    a, b = (values(out, n, "源电流") for n in (1, 2))
    x, y = (values(out, n, "负载电流") for n in (1, 2))
    np.testing.assert_allclose(v1 + a * v.resistance_ohm, v.samples(t), atol=1e-8)
    np.testing.assert_allclose(b + v2 / i.resistance_ohm, i.samples(t), atol=1e-9)
    np.testing.assert_allclose(x + y, a + b, atol=1e-8)
    np.testing.assert_allclose(values(out, 1, "负载端电压"), x * 40)
    np.testing.assert_allclose(values(out, 1, "负载回流压降"), values(out, 4, "回流压降"))
    np.testing.assert_allclose(values(out, 4, "回流电流"), x + y - b, atol=1e-8)


def test_negative_voltage_delivering_power_does_not_trigger_backfeed(engine):
    p, c, spots = coupon()
    d = Drive(shape="dc", amplitude=0, offset=-3, resistance_ohm=1)
    c = c.connect(spots[0].obj, d).connect(spots[1].obj, d).connect(spots[1].obj, Load(resistance_ohm=2))
    out = solve(p, [c], spots)
    info = out[1].capture.info
    assert all(r["min_a"] < 0 and r["mean_w"] > 0 for r in info["port_response"]["source"].values())
    assert all(r["reverse_a"] == 0 for r in info["port_response"]["source"].values())
    assert not any("倒灌" in k for k in info["warnings"])


def test_common_impedance_couples_nets_without_remeshing_for_edits_or_return_probes(engine, monkeypatch):
    p, worker = Project.create(), Session()
    b = p.board

    def make(net, left, right, ground, level):
        drive = Drive(shape="dc", amplitude=level, resistance_ohm=0.2)
        c = Circuit(net, "GND", physical=True).connect(b.pad(left), drive)
        c = c.connect(b.pad(right), Load(resistance_ohm=3.0))
        return c.with_return(left, "source", "J1.2").with_return(right, "load", ground)

    a = make("SDA", "U1.8", "J4.4", "J2.2", 3.3)
    d = make("SCL", "U1.7", "J4.3", "J3.2", 2.8)
    spots = points(b, "U1.8", "J4.4", "U1.7", "J4.3", "J1.2", "J2.2", "J3.2")
    first = solve(p, [a, d], spots[:4], worker)

    def no_mesh(*args, **kwargs):
        pytest.fail("Parameter edits and return probes must not refactor the ground plane")

    monkeypatch.setattr(pad_transient, "build_return", no_mesh)
    a = a.connect(b.pad(a.source), replace(a.drive, amplitude=0.7))
    other = solve(p, [a, d], spots, worker)
    assert values(other, 4, "端电压")[0] > values(first, 4, "端电压")[0] + 0.001
    np.testing.assert_allclose(values(other, 4, "回流压降"), values(other, 7, "回流压降"))
    amps = sum(values(other, n, "源电流") for n in (1, 3))
    np.testing.assert_allclose(amps, -values(other, 5, "回流电流"), atol=1e-8)
    assert len(other[1].capture.info["circuits"]) == 2


def test_missing_and_disconnected_returns_do_not_silently_become_ideal():
    p, c, spots = coupon()
    assert return_pad(p.board, c, "J2.1", "load") is p.board.pad("J2.2")
    no_reference = c.with_reference("", True)
    store(p, {c.net: no_reference})
    assert "回流网络" in Session().solve(p, None, spots)[1].reason
    strip = next(r for r in p.board.regions if r.net == "GND")
    p.board.regions[p.board.regions.index(strip)] = replace(
        strip, geometry=strip.geometry.difference(sh.box(11, 3, 12, 5))
    )
    store(p, {c.net: c})
    out = Session().solve(p, None, spots)
    assert all(not r.curves and "回流断路" in r.reason for r in out.values())


def test_conflicting_drive_of_the_return_is_not_solved_as_two_inconsistent_circuits():
    p, c, spots = coupon()
    reverse = Circuit("GND", "+5V", physical=True).connect(spots[2].obj, Drive())
    store(p, {c.net: c, reverse.net: reverse})
    out = Session().solve(p, None, spots)
    assert all(not r.curves and "同时用作信号" in r.reason for r in out.values())


def test_stored_return_is_bound_to_pad_and_role_and_removal_preserves_other_role(tmp_path):
    p = Project.create()
    a, d = p.board.pad("J1.1"), p.board.pad("J2.1")
    c = Circuit(a.net, "GND", physical=True).connect(a, Drive()).connect(d, Drive(shape="triangle"))
    c = c.connect(a, Load()).with_return(a.ident, "source", "J1.2").with_return(a.ident, "load", "J3.2")
    c = c.with_return(d.ident, "source", "J2.2")
    store(p, {c.net: c})
    p.save(tmp_path / "双源.sform")
    assert circuits(Project.load(p.path)) == {c.net: c}
    assert c.with_reference("GND", False).with_reference("GND", True) == c
    assert not c.with_reference("SDA", True).returns
    reduced = c.remove(a.ident, "source")
    assert reduced.source == d.ident and reduced.drive.shape == "triangle"
    assert return_pad(p.board, reduced, a.ident, "load") is p.board.pad("J3.2")
    assert not reduced.return_id(a.ident, "source")
    raw = deepcopy(p.analysis[KEY])
    for key, value in (("return_pad", "J1.1"), ("return_pad", 3), ("pad", ""), ("pad", "J2.1")):
        p.analysis[KEY] = deepcopy(raw)
        p.analysis[KEY]["nets"][0]["sources"][0][key] = value
        with pytest.raises(DesignError):
            circuits(p)
    p.analysis[KEY] = deepcopy(raw)
    p.analysis[KEY]["nets"][0]["sources"] *= MAX_PORTS
    with pytest.raises(DesignError, match="过多"):
        circuits(p)


def test_old_named_ground_stays_ideal_until_opt_in():
    p = Project.create()
    row = dict(
        net="SDA",
        reference="GND",
        source="U1.8",
        drive=Drive().data(),
        loads=[dict(pad="J4.4", load=Load().data())],
    )
    p.analysis[KEY] = dict(version=1, nets=[row])
    c = circuits(p)["SDA"]
    assert not c.physical and c.drive == Drive() and c.source == "U1.8"
    store(p, {"SDA": c})
    assert p.analysis[KEY]["version"] == 2 and circuits(p)["SDA"] == c
    row["physical"] = True
    p.analysis[KEY] = dict(version=1, nets=[row])
    with pytest.raises(DesignError):
        circuits(p)


def test_extreme_rates_bound_the_common_time_without_changing_drive_frequency():
    held = Drive(shape="square", duty_pct=100, frequency_hz=1e-3)
    fast = Drive(shape="sine", frequency_hz=900e6)
    slow = Drive(frequency_hz=12)
    assert sweep([held, fast]).duration == pytest.approx(4 / fast.frequency_hz)
    combined = sweep([held, slow, fast])
    assert "缩短" in "".join(combined.notes)
    assert combined.trigger == fast
    assert combined.duration * fast.frequency_hz == pytest.approx(128)
    assert combined.step <= 1 / (fast.frequency_hz * 100)


@pytest.mark.external
@pytest.mark.parametrize(
    "profile,path,key,net,pins,grounds",
    [
        (
            "altium-6",
            ".work/boards/PCB_Business_Card.PcbDoc",
            None,
            "NetC2_2",
            ("IC1.7", "C2.2", "R1.2", "R2.2"),
            ("IC1.2", "C2.1"),
        ),
        (
            "easyeda-pro3",
            ".work/upstream/easyeda-viewer/samples/RA6E2-eprj3",
            "PCB1",
            "P213",
            ("H2.16", "U1.7", "X2.1", "C10.2"),
            ("H2.19", "U1.6", "X2.4", "C10.1"),
        ),
    ],
)
def test_imported_boards_two_drives_two_loads_and_ground_edits(
    profile, path, key, net, pins, grounds, engine, monkeypatch
):
    if not Path(path).exists():
        pytest.skip(f"Requires {path}")
    b = open_design(Path(path)).read(key)
    cases = json.loads(Path(f"examples/boards/{profile}.json").read_text("utf-8"))
    p = Project(b, read_cases(cases, b), 1)
    p.case.settings.precise = False
    signals = points(b, *pins, *grounds)
    c = Circuit(net, "GND", physical=True)
    first = Drive(
        amplitude=0.6, offset=2.7, frequency_hz=100e3, edge_s=2e-7, resistance_ohm=0.8, duty_pct=38
    )
    second = Drive(
        shape="sine", amplitude=0.4, offset=3, frequency_hz=50e3, phase_deg=35, resistance_ohm=0.65
    )
    for spot, item in zip(signals[:4], (first, second, Load(resistance_ohm=22), Load(resistance_ohm=47))):
        c = c.connect(spot.obj, item)
    session = Session()
    before = solve(p, [c], signals[:4], session)
    assert before[1].capture.x[-1] == pytest.approx(80e-6)

    def no_rebuild(*args, **kwargs):
        pytest.fail("The four negative contacts are already represented in the terminal matrix")

    monkeypatch.setattr(pad_transient, "build_return", no_rebuild)
    updated = c.connect(signals[1].obj, replace(second, frequency_hz=80e3))
    after = solve(p, [updated], signals, session)
    t = after[1].capture.x
    assert t[-1] == pytest.approx(50e-6)
    currents = {spot.name: values(after, spot.number, "回流电流") for spot in signals[4:]}
    np.testing.assert_allclose(sum(currents.values()), 0, atol=1e-8)
    assert max(np.ptp(values(after, s.number, "回流压降")) for s in signals[4:]) > 1e-5
    for n, (pin, role, item) in enumerate(updated.ports(), 1):
        assert return_pad(b, updated, pin, role).name in currents
        v = values(after, n, "端电压")
        assert abs(values(before, n, "端电压").max() - v.max()) > 1e-7
        if role == "source":
            i = values(after, n, "源电流")
            np.testing.assert_allclose(v + i * item.resistance_ohm, item.samples(t), atol=1e-8)
        else:
            np.testing.assert_allclose(v, values(after, n, "负载电流") * item.resistance_ohm)
