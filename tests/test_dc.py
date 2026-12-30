from math import log, pi

import numpy as np
import pytest
from shapely import Polygon, box

from simulform.board import Board, DesignError, Layer, Pad, Region, Via
from simulform.dc import simulate
from simulform.demo import reference_board, reference_case
from simulform.mesh import triangulate
from simulform.scenario import Link, Load, Scenario, Settings, Source


@pytest.mark.parametrize("amps", [0.0, 1.0, 2.0])
def test_straight_and_return(amps):
    r = simulate(reference_board(), reference_case(amps))
    q = r.loads[0]
    assert q.voltage_v == pytest.approx(5.0 - amps * 0.02, abs=1.0e-6)
    assert q.positive_v == pytest.approx(5 - amps * 0.01)
    assert q.negative_v == pytest.approx(amps * 0.01)
    assert r.copper_w == pytest.approx(amps**2 * 0.02, rel=0.002)
    assert r.electrical.power_error < 1e-6
    assert r.electrical.kcl_error_a < 1e-8
    assert r.electrical.source_a == pytest.approx(amps)
    assert np.linalg.norm(r.electrical.current_density, axis=1).mean() == pytest.approx(
        amps / 0.035, rel=0.0001
    )


def test_temperature_rho():
    b = reference_board()
    c = reference_case()
    cold = simulate(b, c)
    c.settings.temperature_c = 120.0
    hot = simulate(b, c)
    assert hot.copper_w / cold.copper_w == pytest.approx(1.393)
    assert cold.case.settings.temperature_c == 20.0


def test_fast_explicit_and_broken():
    b = reference_board()
    b.layers[0] = Layer("Top")
    c = reference_case()
    with pytest.raises(DesignError, match="铜厚"):
        simulate(b, c)
    c.settings.precise = False
    assert "L1 铜厚" in simulate(b, c).assumptions[0]
    b.regions.pop()
    with pytest.raises(DesignError, match="回流断路"):
        simulate(b, c)
    c.loads[0].amps = float("nan")
    with pytest.raises(DesignError, match="负载电流"):
        simulate(b, c)


def test_quarter_annulus():
    ri, ro = 8.0, 10.0
    b = Board("arc", "test", [Layer("Top", 35.0)], box(-2, -2, 12, 12))
    # Current along a 90-degree annulus with radial equipotential terminal faces.
    angles = np.linspace(0, pi / 2, 201)
    shape = Polygon(
        [(r * np.cos(a), r * np.sin(a)) for r, aa in [(ri, angles), (ro, angles[::-1])] for a in aa]
    )
    b.regions.append(Region("r", "V", 0, shape))
    for i, (x, y, w, h, net) in enumerate(
        [(9.0, -0.5, 2.0, 1.0, "V"), (-0.5, 9.0, 1.0, 2.0, "V"), (1.0, 1.0, 1.0, 1.0, "G")]
    ):
        b.pads.append(Pad(str(i), "P", str(i), net, (x, y), (0,), w, h))
    c = Scenario(
        "arc", Source(("0",), ("2",)), [Load("arc", ("1",), ("2",), 1.0)], settings=Settings(mesh_mm=0.2)
    )
    r = simulate(b.finish(), c)
    expected = 1.724e-5 / 0.035 * (pi / 2) / log(ro / ri)
    assert r.loads[0].drop_v == pytest.approx(expected, rel=0.003)


def via_example():
    b = Board("vias", "test", [Layer("top", 35, 0.965), Layer("bottom", 35)], box(-2, -2, 6, 3))
    for i in range(2):
        b.pads.append(Pad(f"p{i}", "P", str(i), "V", (1.0, 0.0), (i,), 4, 1.0))
        b.vias.append(Via(f"v{i}", "V", (2.0 * i, 0.0), 0.6, 0.3, 0, 1))
    b.pads.append(Pad("g", "G", "1", "G", (4, 0), (0,), 1.0, 1.0))
    c = Scenario(
        "via",
        Source(("p0",), ("g",)),
        [Load("test", ("p1",), ("g",), 2.0)],
        settings=Settings(plating_um=20),
    )
    return b.finish(), c


def test_equal_and_unequal_vias():
    from dataclasses import replace

    b, c = via_example()
    r = simulate(b, c)
    expected = 1.724e-5 / (pi * 0.02 * 0.32)
    assert r.loads[0].drop_v == pytest.approx(expected, rel=0.005)
    assert [v["current_a"] for v in r.branches()] == pytest.approx([1.0, 1.0], rel=0.02)
    b.vias[0] = replace(b.vias[0], drill=0.14)
    r = simulate(b, c)
    assert [v["current_a"] for v in r.branches()] == pytest.approx([2 / 3, 4 / 3], rel=0.02)
    b.vias[0] = replace(b.vias[0], end=None)
    for precise in [False, True]:
        c.settings.precise = precise
        with pytest.raises(DesignError, match="起止层"):
            simulate(b, c)


def test_resistive_branches_and_multiple_loads():
    b = Board("bridge", "test", [Layer("L1", 35.0)], box(-1, -1, 20, 3))
    for i, net in enumerate(["A", "B", "GND", "PGND"]):
        b.pads.append(Pad(net, "J", str(i), net, (i * 3.0, 0.0), (0,), 1.0, 1.0))
    c = Scenario(
        "parallel",
        Source(("A",), ("GND",)),
        [Load("x", ("B",), ("PGND",), 1.3), Load("y", ("B",), ("PGND",), 0.7)],
        [Link("R1", "A", "B", 0.02), Link("R2", "A", "B", 0.02), Link("R9", "GND", "PGND", 0.01)],
    )
    r = simulate(b.finish(), c)
    assert r.loads[1].voltage_v == pytest.approx(4.96)
    assert [br["current_a"] for br in r.branches()] == pytest.approx([1.0, 1.0, -2.0])
    assert r.copper_w == 0.0 and r.electrical.loss_w == pytest.approx(0.08)
    c.links.pop(1)
    assert simulate(b, c).loads[0].voltage_v == pytest.approx(4.94)
    c.links.pop()
    with pytest.raises(DesignError, match="PGND"):
        simulate(b, c)


@pytest.mark.parametrize(("currents", "ret"), [((0.1,), 1.1), ((0.06, 0.04), 1.1), ((0.125,), 1.846)])
def test_nearly_ideal_open_stub_preserves_return_balance(currents, ret):
    # The unconnected end of the stub draws zero current. Its large
    # conductance must not affect the shared return or port steps.
    b = Board("stub", "test", [Layer("top", 35)], box(-1, -1, 10, 1))
    for i, pin in enumerate("SGLRX"):
        b.pads.append(Pad(pin, "J", str(i), pin, (2 * i, 0), (0,), 1, 1))
    case = Scenario(
        "stub",
        Source(("S",), ("G",)),
        [Load(str(i), ("L",), ("R",), amps) for i, amps in enumerate(currents)],
        [Link("p", "S", "L", 3.0), Link("g", "G", "R", ret), Link("stub", "R", "X", 1e-9)],
    )
    r = simulate(b.finish(), case)
    e = r.electrical
    assert e.kcl_error_a < 1e-10
    assert e.power_error < 1e-10
    assert e.source_a == pytest.approx(sum(currents), abs=1e-11)
    assert e.terminal_current[r.network.minus] == pytest.approx(-sum(currents), abs=1e-11)
    for load, port in zip(e.loads, e.port_resistance, strict=True):
        assert load.drop_v == pytest.approx(sum(currents) * (3.0 + ret), abs=1e-11)
        assert port == pytest.approx((3.0, ret), abs=1e-10)
    assert e.branch_current[-1] == pytest.approx(0.0, abs=1e-11)


def test_slot_and_island():
    b = reference_board()
    b.holes.append(box(10, 7, 10.02, 9))
    b.regions.append(Region("island", "+5V", 0, box(9.0, 6.0, 11.0, 7.0)))
    with pytest.raises(DesignError, match="断路"):
        simulate(b, reference_case())
    shape = box(0, 0, 10, 4).difference(box(5, 1.1, 5.001, 4.1))
    t = triangulate(shape, 1.25)
    assert t.area.sum() == pytest.approx(shape.area, abs=1e-9)
    assert max(Polygon(v).difference(shape).area for v in t.xy) < 1.0e-10
