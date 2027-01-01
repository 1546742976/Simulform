"""A board channel must be traceable to this board, route, endpoint and actual capture."""

from copy import deepcopy
from dataclasses import replace

import numpy as np
import pytest

from simulform.batch import solve_cases
from simulform.board import DesignError, Trace, Via
from simulform.project import Project
from simulform.signals.board_channels import board_channels, local_voltage, route_position
from simulform.signals.bridge import local_circuit, loop_experiment
from simulform.signals.circuit import Experiment
from simulform.signals.lab import recipe, run_lab
from simulform.signals.ngspice import find_engine

SDA = dict(source="U1.8", destination="J4.4")
SCL = dict(source="U1.7", destination="J4.3")


@pytest.fixture
def spice():
    try:
        find_engine()
    except DesignError:
        pytest.skip("requires ngspice")


def _run(project, kind, **routes):
    data = dict(recipe(kind), routes=routes)
    return project, data, run_lab(data, project)


def _at(run, name):
    project, _, capture = run
    obj = project.board.pad(name)
    rows = board_channels(*run, obj, 0, obj.pos)
    assert all(key in capture.channels() and note for key, note in rows)
    return [key for key, _ in rows]


@pytest.mark.parametrize(
    "kind,key,source,destination,driver",
    [
        ("i2c", "SDA", "U1.8", "J4.4", "I(RSDA)"),
        ("spi", "SCK", "U1.7", "J4.3", None),
        ("uart", "RX", "U1.5", "J4.1", "I(RRX)"),
        ("adc", "PIN", "R1.1", "U1.1", "I(Rd)"),
    ],
)
def test_pi_nodes_and_branch_current(spice, kind, key, source, destination, driver):
    run = _run(Project.create(), kind, **{key: dict(source=source, destination=destination)})
    p, _, c = run
    current = f"I(Rpcb_{key})"
    start, middle, end = f"V({key}_PCB)", f"V({key}_SERIES)", f"V({key})"
    assert _at(run, source) == [start, current] + ([driver] if driver else [])
    assert _at(run, destination) == [end, current]
    assert not {current, middle, start}.intersection(c.info["visible"])
    route = c.info["routes"][key]
    np.testing.assert_allclose(
        c.values[start] - c.values[middle], c.values[current] * route["r_ohm"], atol=1e-9
    )
    t = next(t for t in p.board.traces if t.net == route["net"])
    pos = t.points[1]
    assert [k for k, _ in board_channels(*run, t, 0, pos)] == [current]
    _, fraction = route_position(*run, t, 0, pos, key)
    label, volts, note = local_voltage(*run, t, 0, pos)
    assert label.startswith(route["net"]) and "估算" in label and "电阻" in note and "电感" in note
    np.testing.assert_allclose(
        volts, c.values[start] * (1 - fraction) + c.values[end] * fraction, atol=1e-12
    )
    if kind == "adc":  # The imported ADC trace runs in the opposite direction.
        assert fraction > 0.5


def test_vias_reversed_trace_and_unused_tail(spice):
    p = Project.create()
    board = p.board
    a, b = (board.pad(SDA[key]) for key in ("source", "destination"))
    via1 = Via("vx1", "SDA", (32.25, 14), 0.55, 0.26, 0, 3)
    via2 = Via("vx2", "SDA", (33.81, 8), 0.55, 0.26, 0, 3)
    board.vias.extend((via1, via2))
    board.traces = [t for t in board.traces if t.net != "SDA"]
    middle = Trace("middle", "SDA", 3, (via2.pos, via1.pos), 0.31)
    tail = Trace("to_pad", "SDA", 0, (via2.pos, b.pos, (33.81, 2)), 0.23)
    board.traces.extend((Trace("first", "SDA", 0, (a.pos, via1.pos), 0.16), middle, tail))
    run = _run(p, "uart", RX=SDA)
    c = run[-1]
    assert route_position(*run, via1, 0, via1.pos, "RX") == (1, 0)
    assert route_position(*run, via2, 3, via2.pos, "RX") == (5, 0)
    assert route_position(*run, via2, 0, via2.pos, "RX") == (7, 1)
    assert route_position(*run, middle, 3, via1.pos, "RX") == (4, 0)
    assert route_position(*run, tail, 0, (33.81, 3), "RX") is None
    assert not board_channels(*run, tail, 0, (33.81, 3))
    assert local_voltage(*run, middle, 0, via1.pos) is None
    # A barrel has no L in this model. Its voltage change is purely I times R.
    delta = local_voltage(*run, via1, 0, via1.pos)[1] - local_voltage(*run, via1, 3, via1.pos)[1]
    rv = sum(s["r_ohm"] for s in c.info["routes"]["RX"]["sections"] if s["ident"] == via1.ident)
    np.testing.assert_allclose(delta, rv * c.values["I(Rpcb_RX)"], atol=1e-10)


def test_tdr_rejects_unbound_stale_and_unrelated_hits():
    p = Project.create()
    board = p.board
    pad = board.pad("U1.8")
    branch = replace(pad, ident="extra", ref="J99", pos=(36, 18))
    board.pads.append(branch)
    board.__dict__.pop("by_id", None)
    extra = Trace("branch", "SDA", 0, (pad.pos, branch.pos), 0.23)
    board.traces.append(extra)
    run = _run(p, "tdr", LINE=SDA)
    _, data, c = run
    assert _at(run, "U1.8")[0] == "V(TX)"
    assert _at(run, "J4.4") == ["V(RX)", "I(RX)"]
    assert not _at(run, branch.ident)
    assert not board_channels(*run, extra, 0, branch.pos)
    assert not board_channels(*run, pad, 3, pad.pos)
    assert not board_channels(*run, pad, 0, branch.pos)
    assert not board_channels(*run, board.regions[0], 0, pad.pos)
    stale = deepcopy(data)
    stale["routes"]["LINE"]["source"] = branch.ident
    assert not board_channels(p, stale, c, pad, 0, pad.pos)
    stale = deepcopy(data)
    stale["config"]["params"]["edge"] *= 2
    assert not board_channels(p, stale, c, pad, 0, pad.pos)
    stale = deepcopy(data)
    stale["routes"]["LINE"]["er"] = 9.2
    assert not board_channels(p, stale, c, pad, 0, pad.pos)
    p.case.settings.temperature_c += 1
    assert not _at(run, "J4.4")
    p.case.settings.temperature_c -= 1
    board.fingerprint = "other"
    assert not _at(run, "J4.4")


def test_differential_endpoints_and_crosstalk_are_not_single_ended_guesses():
    p = Project.create()
    pair = _run(p, "skew", P=SDA, N=SCL)
    assert _at(pair, "U1.8") == ["V(P_TX)"]
    assert _at(pair, "J4.3") == ["V(N)", "V(DIFF)", "V(CM)", "I(N)"]
    pair[1]["routes"]["P"] = SCL
    assert not _at(pair, "J4.3")
    xtalk = _run(p, "xtalk", P=SDA, N=SCL)
    assert _at(xtalk, "U1.7") == ["V(NEXT)", "I(NEAR)"]
    assert _at(xtalk, "J4.3") == ["V(FEXT)", "I(FAR)"]
    usb = _run(p, "usb", P=SDA, N=SCL)
    n = p.board.pad("J4.3")
    name, evidence = board_channels(*usb, n, 0, n.pos)[0]
    assert name == "V(RX)" and "差模" in evidence
    rf = _run(p, "rfline", LINE=SDA)
    assert _at(rf, "J4.4") == ["S22 幅值", "S22 相位", "S21 幅值", "S21 相位"]


def test_firmware_paths_distinguish_driver_capacitor_and_logic():
    p = Project.create()
    rc = _run(p, "stm32f407", RC=SDA)
    assert _at(rc, "U1.8") == ["V(OUT)", "I(R)"]
    assert _at(rc, "J4.4") == ["V(C)", "V(IN)", "I(R)"]
    pair = _run(p, "pair", AB=SDA, BA=SCL)
    assert _at(pair, "U1.8") == ["V(A_OUT)", "I(R_AB)"]
    assert _at(pair, "J4.3") == ["V(C_BA)", "V(A_IN)", "I(R_BA)"]


def test_circuit_uses_only_explicit_pads_and_measured_branches(spice):
    p = Project.create()
    exp = local_circuit(p.board, {"R1": 1000}, "ADC", "GND")
    exp.probes.append("i(r1)")
    data = dict(type="circuit", config=exp.data())
    run = p, data, run_lab(data, p)
    assert _at(run, "R1.1") == ["V(IN)", "I(Vstim)", "i(r1)"]
    assert not _at(run, "U1.1")  # same ADC net, outside this local circuit
    assert not _at(run, "R2.2")  # same ground, unselected component
    data["config"]["mapping"]["IN"] = ["U1.1"]
    assert not _at(run, "U1.1")


def test_explicit_single_node_wire_requires_its_exact_path(spice):
    p = Project.create()
    board = p.board
    branch = Trace("other", "PWM_A", 0, ((39, 18.75), (39, 21)), 0.25)
    board.traces.append(branch)
    trace = next(t for t in board.traces if t.net == "PWM_A")
    exp = Experiment(
        "Logic",
        "V1 gate 0 3.3\nR1 gate 0 100k",
        ["V(gate)", "I(R1)"],
        mapping={"gate": ["U1.9", "J5.1"]},
    )
    data = dict(type="circuit", config=exp.data())
    run = p, data, run_lab(data, p)
    rows = board_channels(*run, trace, 0, (37, 18.75))
    assert len(rows) == 1 and rows[0][0] == "V(gate)" and "等电位" in rows[0][1]
    assert not board_channels(*run, branch, 0, (39, 19.5))
    assert not board_channels(*run, trace, 1, (37, 18.75))
    exp.mapping["gate"].pop()
    data = dict(type="circuit", config=exp.data())
    assert not board_channels(p, data, run_lab(data, p), trace, 0, (37, 18.75))


def test_load_loop_limits_differential_probe_to_that_load(spice):
    p = Project.create()
    p.case.settings.thermal = False
    runs = {}
    assert not solve_cases(p, [1], lambda index, result: runs.update({index: result}))
    data = dict(type="circuit", config=loop_experiment(p, runs[1]).data())
    run = p, data, run_lab(data, p)
    for pin in ("J2.1", "J2.2"):
        assert _at(run, pin) == ["V(POS,NEG)", "I(Istep)", "I(Cdec)"]
    for pin in ("J3.1", "J3.2", "J1.1", "J1.2"):
        assert not _at(run, pin)
