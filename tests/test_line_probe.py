"""Local TDR cross-checks against travelling waves and junction continuity."""

from copy import deepcopy
from itertools import pairwise

import numpy as np
import pytest
import shapely as sh

from simulform.board import Board, DesignError, Layer, Pad, Region, Trace, Via
from simulform.project import Project
from simulform.signals.lab import recipe, run_lab
from simulform.signals.line_probe import local_step
from simulform.signals.si_channel import from_route


def experiment(project, source="U1.8", destination="J4.4", load="open"):
    data = recipe("tdr")
    data["routes"] = {"LINE": {"source": source, "destination": destination}}
    data["config"]["params"].update(voltage=3.3, rs=31, load=load, edge=2e-12, rounds=2)
    return data, run_lab(data, project)


@pytest.mark.parametrize("load", ["open", "short", "resistor", "match"])
def test_incident_and_return_waves_including_last_in_flight(load):
    project = Project.create()
    data, cap = experiment(project, load=load)
    original = deepcopy(data)
    trace = next(t for t in project.board.traces if t.net == "SDA")
    portion = 0.75
    point = sh.LineString(trace.points).interpolate(portion, normalized=True)
    t, volts, amps, detail = local_step(project, data, cap, trace, 0, point.coords[0])
    assert data == original and "U1.8" in detail and "J4.4" in detail
    m = cap.info["measurements"]
    delay, rise = m["delay_s"], m["edge_s"]
    start = cap.info["focus"][0] - rise / 2
    forward, backward = np.zeros_like(t), np.zeros_like(t)
    for cycle in range(3):
        amp = m["launch_v"] * (m["source_gamma"] * m["load_gamma"]) ** cycle
        incident = start + (2 * cycle + portion) * delay
        reflected = start + (2 * cycle + 2 - portion) * delay
        forward += amp * np.clip((t - incident) / rise, 0, 1)
        backward += amp * m["load_gamma"] * np.clip((t - reflected) / rise, 0, 1)
    np.testing.assert_allclose(volts, forward + backward, atol=2e-11)
    np.testing.assert_allclose(amps, (forward - backward) / m["first_z0_ohm"], atol=2e-12)
    assert np.any(np.isclose(t, start + portion * delay, rtol=0, atol=1e-20))
    assert np.all(np.diff(t) > 0) and t[-1] == cap.x[-1]


def test_reversed_path_preserves_original_endpoints_and_direction():
    project = Project.create()
    data, cap = experiment(project, "J4.4", "U1.8")
    for name, endpoint in (("J4.4", "TX"), ("U1.8", "RX")):
        pad = project.board.pad(name)
        t, v, a, detail = local_step(project, data, cap, pad, 0, pad.pos)
        assert t is cap.x and endpoint in detail
        assert v is cap.values[f"V({endpoint})"] and a is cap.values[f"I({endpoint})"]
    trace = next(t for t in project.board.traces if t.net == "SDA")
    t, volts, amps, _ = local_step(project, data, cap, trace, 0, (33.81, 6.5))
    m = cap.info["measurements"]
    start = cap.info["focus"][0] - m["edge_s"] / 2
    arrival = start + m["delay_s"] / m["length_mm"]
    assert np.interp(arrival, t, volts) == pytest.approx(0, abs=1e-10)
    assert np.interp(arrival + m["edge_s"], t, amps) == pytest.approx(m["launch_v"] / m["first_z0_ohm"])


def test_merged_subdivision_and_first_impedance_transition():
    project = Project.create()
    data, cap = experiment(project, "J1.1", "J2.1")
    path = cap.info["routes"]["LINE"]
    assert len(path["sections"]) == 3
    first, last = from_route(path)
    m = cap.info["measurements"]
    start = cap.info["focus"][0] - m["edge_s"] / 2
    den = first.z + last.z + (first.resistance + last.resistance) / 2
    launch = m["launch_v"]
    trace = next(t for t in project.board.traces if t.ident == "T4")
    t, v, a, _ = local_step(project, data, cap, trace, 0, (30, 32))
    # The second T4 piece was merged into a single line, without a fake junction.
    remaining = (41.32 - 30) * 0.001 / first.length * first.delay
    assert np.interp(start + first.delay - remaining, t, v) == pytest.approx(0, abs=2e-8)
    assert np.interp(start + first.delay, t, v) == pytest.approx(launch)
    echo = launch * (1 - 2 * first.z / den)
    after = start + first.delay + remaining + 2 * m["edge_s"]
    assert np.interp(after, t, v) == pytest.approx(launch + echo)
    assert np.interp(after, t, a) == pytest.approx((launch - echo) / first.z)
    trace = next(t for t in project.board.traces if t.ident == "T5")
    t, v, a, _ = local_step(project, data, cap, trace, 0, (52.34, 32))
    when = start + first.delay + last.delay / 2 + 2 * m["edge_s"]
    assert np.interp(when, t, v) == pytest.approx(launch * 2 * last.z / den)
    assert np.interp(when, t, a) == pytest.approx(launch * 2 / den)


def test_barrel_faces_share_current_and_drop_only_series_resistance():
    board = Board("Via", "test", [Layer("Top"), Layer("Ground"), Layer("Bottom")], sh.box(0, 0, 40, 10))
    board.pads = [
        Pad("A", "", "", "SIG", (5, 5), (0,), 2, 2),
        Pad("B", "", "", "SIG", (35, 5), (2,), 2, 2),
    ]
    via = Via("V", "SIG", (20, 5), 0.7, 0.35, 0, 2)
    board.vias.append(via)
    board.traces = [
        Trace("L", "SIG", 0, ((5, 5), via.pos), 0.3),
        Trace("R", "SIG", 2, (via.pos, (35, 5)), 0.4),
    ]
    board.regions.append(Region("G", "GND", 1, board.outline.difference(sh.Point(via.pos).buffer(0.6))))
    project = Project.create(board)
    data, cap = experiment(project, "A", "B", "resistor")
    sections = cap.info["routes"]["LINE"]["sections"]
    taps = [local_step(project, data, cap, via, layer, via.pos) for layer in range(3)]
    for i, (a, b) in enumerate(pairwise(taps), 1):
        assert "串联电阻" in a[3] and np.max(a[2]) > 0
        np.testing.assert_array_equal(a[0], b[0])
        np.testing.assert_allclose(a[2], b[2], atol=1e-12)
        np.testing.assert_allclose(a[1] - b[1], a[2] * sections[i]["r_ohm"], atol=1e-12)


def test_unrelated_stale_and_cancelled_hits():
    project = Project.create()
    data, cap = experiment(project)
    trace = next(t for t in project.board.traces if t.net == "SDA")
    pad = project.board.pad("U1.7")
    assert local_step(project, data, cap, pad, 0, pad.pos) is None
    assert local_step(project, data, cap, trace, 1, (32.25, 15)) is None
    assert local_step(project, data, cap, trace, 0, (0, 0)) is None
    with pytest.raises(DesignError, match="取消"):
        local_step(project, data, cap, trace, 0, (32.25, 15), cancel=lambda: True)
    data["config"]["params"]["voltage"] = 1.2
    assert local_step(project, data, cap, trace, 0, (32.25, 15)) is None
