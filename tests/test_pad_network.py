"""Physical topology and units for custom pad excitation networks."""

import json
import math
from dataclasses import replace
from pathlib import Path

import pytest
import shapely as sh

from simulform.board import Board, Component, DesignError, Layer, Pad, Region, Trace, Via
from simulform.demo import reference_board
from simulform.project import Project
from simulform.signals import pad_network
from simulform.signals.pad_network import build_network
from simulform.signals.pointwaves import Spot
from simulform.signals.route import extract


def pad(name, x, y, k=0):
    # Many real SMD pads have the plating flag off and no actual bore.
    return Pad(name, "", "", "SIG", (x, y), (k,), 1, 1, plated=False)


def coupon(layers=1):
    board = Board(
        "Coupon",
        "test",
        [Layer(str(k), 35, 0.2, 4.2) for k in range(layers)],
        sh.box(0, 0, 20, 20),
    )
    board.pads = [pad("A", 2, 8), pad("B", 18, 8)]
    return board


def trace(name, *points, k=0, width=0.4):
    return Trace(name, "SIG", k, points, width)


def oriented(net, probe):
    """Endpoints in the sensor's positive direction, not necessarily the graph traversal."""
    index, sign, text = net.sensors[probe]
    edge = net.edges[index]
    assert sign in (-1, 1) and "为正" in text
    return (edge.a, edge.b) if sign == 1 else (edge.b, edge.a)


def test_drives_alone_keep_their_physical_path_and_probe_polarity():
    b = coupon()
    a, z = b.pads
    wire = trace("trunk", a.pos, z.pos)
    b.traces = [wire]
    taps = [Spot(1, wire, 0, (6, 8)), Spot(2, wire, 0, (14, 8))]
    p = Project.create(b)
    for first, second in ((a, z), (z, a)):
        net = build_network(p, first, [], taps, "", sources=[second])
        assert not net.loads and net.source == net.sources[first.ident] == 1
        assert net.sources[second.ident] != net.source and len(net.edges) == 3
        assert oriented(net, 1) == (net.sources["A"], net.probes[1])
        assert oriented(net, 2) == (net.probes[1], net.probes[2])
        assert net.positions[net.probes[2]] == (14, 8, 0)
        assert len(net.positions) == 4


def test_independent_drives_and_loads_at_a_junction_keep_distinct_sensors():
    b = coupon()
    a, z = b.pads
    c, d = pad("C", 10, 16), pad("D", 10, 2)
    b.pads.extend((c, d))
    middle = (10, 8)
    trunk = trace("trunk", a.pos, z.pos)
    up = trace("up", middle, c.pos)
    down = trace("down", d.pos, middle)
    b.traces = [trunk, up, down]
    b.declared_nets.add("GND")
    taps = [Spot(i, wire, 0, middle) for i, wire in enumerate(b.traces, 1)]
    p = Project.create(b)
    for first, second in ((a, z), (z, a)):
        net = build_network(p, first, [c, d, z], taps, "GND", sources=[second], physical=True)
        node = net.probes[1]
        assert node == net.probes[2] == net.probes[3]
        assert net.loads["B"] == net.sources["B"]
        assert oriented(net, 1) == (net.sources["A"], node)
        assert oriented(net, 2) == (node, net.loads["C"])
        assert oriented(net, 3) == (net.loads["D"], node)
        assert net.positions[node] == (*middle, 0)
        assert "不计回流阻抗" not in "".join(net.notes) and "实际铜阻" in "".join(net.notes)


def test_reversed_subdivision_and_passive_pad_use_the_local_drawing_direction():
    b = coupon()
    a, z = b.pads
    testpoint = pad("TP", 11, 8)
    b.pads.append(testpoint)
    wire = trace("reversed", (12, 8), (6, 8))
    b.traces = [trace("left", a.pos, (6, 8)), wire, trace("right", (12, 8), z.pos)]
    taps = [Spot(1, wire, 0, (8, 8)), Spot(2, testpoint, 0, testpoint.pos)]
    net = build_network(Project.create(b), a, [z], taps, "")
    assert len(net.edges) == 3
    assert oriented(net, 1) == (net.probes[2], net.probes[1])
    assert oriented(net, 2) == (net.loads["B"], net.probes[2])


def test_closed_polyline_keeps_both_paths_for_backfeed():
    b = coupon()
    a, z = b.pads
    ring = trace("ring", (10, 4), (2, 4), a.pos, (2, 12), (18, 12), z.pos, (18, 4), (10, 4))
    b.traces = [ring]
    tap = Spot(1, ring, 0, (10, 4))
    net = build_network(Project.create(b), z, [], [tap], "", sources=[a])
    assert len(net.edges) == 3
    assert oriented(net, 1) == (net.sources["B"], net.probes[1])
    lengths = sorted(e.r_ohm * 0.035 * ring.width / 1.724e-5 for e in net.edges)
    assert lengths == pytest.approx([12, 12, 24])
    # A single cut opens the ring but leaves its copper geometrically connected.
    b.holes.append(sh.box(7, 3, 8, 5))
    single = build_network(Project.create(b), z, [], [], "", sources=[a])
    assert len(single.edges) == 1 and single.edges[0].r_ohm == pytest.approx(1.724e-5 * 24 / (0.035 * 0.4))
    b.holes.append(sh.box(6, 11, 9, 13))
    with pytest.raises(DesignError, match="信号源 A .*断路"):
        build_network(Project.create(b), z, [], [], "", sources=[a])


def test_disconnected_second_drive_and_foreign_shorts_are_blocking():
    b = coupon()
    a, z = b.pads
    with pytest.raises(DesignError, match="信号源 B .*断路"):
        build_network(Project.create(b), a, [], [], "", sources=[z])
    b = coupon()
    a, z = b.pads
    b.traces = [trace("wire", a.pos, z.pos), Trace("ground", "GND", 0, ((10, 3), (10, 13)), 0.5)]
    with pytest.raises(DesignError, match="GND.*短路"):
        build_network(Project.create(b), a, [], [], "GND", sources=[z], physical=True)


@pytest.mark.parametrize("bypass", [False, True])
def test_signal_sheet_has_finite_resistance_and_interpolated_probes(bypass):
    """The reference strip is exactly 10 mΩ, including when it bypasses a drawn trace."""
    b = reference_board()
    a, z = b.pad("J1.1"), b.pad("J2.1")
    region = next(r for r in b.regions if r.net == "+5V")
    middle = ((a.pos[0] + z.pos[0]) / 2, 8)
    taps = [Spot(1, region, 0, middle), Spot(2, a, 0, a.pos), Spot(3, z, 0, z.pos)]
    if bypass:
        b.traces.append(Trace("parallel", "+5V", 0, (a.pos, z.pos), 0.2))
        taps.append(Spot(4, b.traces[0], 0, middle))
    p = Project.create(b)
    for first, second in ((a, z), (z, a)):
        net = build_network(p, first, [second], taps, "GND", physical=True)
        assert net.source == 1 and len(net.edges) == 1 and not net.missing
        edge = net.edges[0]
        assert edge.r_ohm == pytest.approx(0.01, rel=1e-6)
        assert edge.c_f == edge.l_h == 0
        assert net.voltages[1] == pytest.approx({1: 0.5, 2: 0.5})
        assert net.currents[2] == pytest.approx({net.probes[2]: 100.0, net.probes[3]: -100.0})
        assert net.currents[3] == pytest.approx({net.probes[2]: -100.0, net.probes[3]: 100.0})
        assert 1 not in net.currents and "等电位" not in "".join(net.notes)
        if bypass:
            assert net.voltages[4] == pytest.approx(net.voltages[1])


def test_probing_an_open_stub_does_not_short_the_supply_plane():
    b = coupon()
    a, z = b.pads
    b.regions = [Region("plate", "SIG", 0, sh.box(1, 7.5, 19, 8.5))]
    stub = trace("stub", (10, 8), (10, 14))
    b.traces = [stub]
    b.declared_nets.add("GND")
    project = Project.create(b)
    before = build_network(project, a, [z], [], "GND", physical=True)
    after = build_network(project, a, [z], [Spot(1, stub, 0, (10, 12))], "GND", physical=True)
    assert len(after.edges) == 1 and after.edges[0].r_ohm > 0.0
    assert after.edges[0].r_ohm == pytest.approx(before.edges[0].r_ohm, rel=1e-8)
    assert after.voltages[1] == pytest.approx({1: 0.5, 2: 0.5}, abs=0.001)


def test_multi_terminal_sheet_preserves_common_mode_and_source_to_source_conduction():
    b = coupon()
    a, z = b.pads
    c = pad("C", 10, 14)
    b.pads.append(c)
    b.regions = [Region("plate", "SIG", 0, sh.box(1, 4, 19, 16))]
    b.declared_nets.add("GND")
    taps = [Spot(i, pin, 0, pin.pos) for i, pin in enumerate(b.pads, 1)]
    taps.append(Spot(4, b.regions[0], 0, (10, 8)))
    net = build_network(Project.create(b), a, [c], taps, "GND", sources=[z], physical=True)
    assert net.sources == {"A": 1, "B": 2} and net.loads == {"C": 3}
    assert len(net.edges) == 3 and set(net.positions) == {1, 2, 3}
    assert sum(net.voltages[4].values()) == pytest.approx(1.0)
    assert all(sum(row.values()) == pytest.approx(0.0, abs=1e-9) for row in net.currents.values())
    for edge in net.edges:
        assert 1.0 / edge.r_ohm == pytest.approx(-net.currents[edge.a][edge.b])


def test_branched_single_layer_and_exact_probe_on_bent_trace():
    b = coupon()
    a, b1 = b.pads
    c = pad("C", 14, 16)
    b.pads.append(c)
    trunk = trace("trunk", a.pos, b1.pos)
    leg = trace("leg", (10, 8), (10, 16), c.pos)
    # A closed loop attached by a spur has no selected terminal or measurement.
    b.traces = [
        trunk,
        leg,
        trace("stub", (15, 8), (15, 5)),
        trace("ring1", (15, 5), (13, 4), (15, 3)),
        trace("ring2", (15, 5), (17, 4), (15, 3)),
    ]
    points = [Spot(3, trunk, 0, (10, 8)), Spot(8, leg, 0, (11, 16.1)), Spot(9, a, 0, a.pos)]
    p = Project.create(b)
    net = build_network(p, a, [b1, c], points, "")
    assert net.source == net.probes[9] == 1 and not net.missing
    assert len(net.edges) == 4
    expected = {
        frozenset((1, net.probes[3])): 8,
        frozenset((net.probes[3], net.loads["B"])): 8,
        frozenset((net.probes[3], net.probes[8])): 9,
        frozenset((net.probes[8], net.loads["C"])): 3,
    }
    for edge in net.edges:
        length = expected.pop(frozenset((edge.a, edge.b)))
        assert edge.r_ohm == pytest.approx(1.724e-5 * length / (0.035 * trunk.width))
        assert edge.l_h == edge.c_f == 0
    assert not expected and "不计回流阻抗" in "".join(net.notes)
    assert len(build_network(p, a, [b1], [], "").edges) == 1


def test_source_alone_and_unrelated_or_invalid_spots():
    b = coupon()
    a, b1 = b.pads
    p = Project.create(b)
    spots = [
        Spot(1, a, 0, a.pos),
        Spot(2, b1, 0, b1.pos),
        Spot(3, a, 1, a.pos),
        Spot(4, a, 0, (5, 5)),
        Spot(5, replace(a), 0, a.pos),
        Spot(6, a, 0, (math.nan, 8)),
    ]
    net = build_network(p, a, [], spots, "")
    assert not net.edges and not net.loads and net.probes == {1: 1}
    assert net.missing.keys() == {2, 3, 4, 5, 6} and "未连通" in net.missing[2]
    with pytest.raises(DesignError, match="断路"):
        build_network(p, a, [b1], [], "")
    with pytest.raises(DesignError, match="取消"):
        build_network(p, a, [], [], "", cancel=lambda: True)
    with pytest.raises(DesignError, match="回流"):
        build_network(p, a, [], [], "SIG")
    with pytest.raises(DesignError, match="当前板图"):
        build_network(p, replace(a), [], [], "")


@pytest.mark.parametrize("kind", ["trace", "pour", "islands", "other_layer"])
def test_cutouts_and_islands_cannot_bridge_by_net_name(kind):
    b = coupon(2)
    a, b1 = b.pads
    zone = sh.box(1, 7, 19, 9)
    if kind == "trace":
        obj = trace("wire", a.pos, b1.pos)
        b.traces.append(obj)
    else:
        if kind == "islands":
            zone = zone.difference(sh.box(9, 6, 11, 10))
        obj = Region("P", "SIG", int(kind == "other_layer"), zone)
        b.regions.append(obj)
    if kind in ("trace", "pour"):
        b.holes.append(sh.box(9, 2, 11, 18))
    p = Project.create(b)
    spots = [Spot(1, obj, obj.layer, (14, 8)), Spot(2, obj, obj.layer, (10, 8))]
    net = build_network(p, a, [], spots, "")
    assert not net.probes and net.missing.keys() == {1, 2}
    with pytest.raises(DesignError, match="断路"):
        build_network(p, a, [b1], [], "")


def test_contacted_plane_is_explicitly_ideal_only_on_connected_island():
    b = coupon()
    a, b1 = b.pads
    zone = Region("P", "SIG", 0, sh.box(1, 7, 19, 9))
    b.regions.append(zone)
    wire = trace("T", a.pos, b1.pos)
    b.traces.append(wire)
    spots = [Spot(2, zone, 0, (10, 8)), Spot(8, wire, 0, (15, 8))]
    net = build_network(Project.create(b), a, [b1], spots, "")
    assert not net.edges and net.loads["B"] == net.probes[2] == net.probes[8] == net.source
    assert "铺铜按等电位" in "".join(net.notes)


def test_layer_change_requires_actual_plating_and_preserves_barrel_taps():
    b = coupon(3)
    a = b.pads[0]
    b1 = b.pads[1] = pad("B", 18, 8, 2)
    via = Via("V", "SIG", (10, 8), 0.8, 0.3, 0, 2)
    b.traces = [trace("L", a.pos, via.pos), trace("R", via.pos, b1.pos, k=2)]
    p = Project.create(b)
    with pytest.raises(DesignError, match="断路"):
        build_network(p, a, [b1], [], "")
    b.vias.append(via)
    taps = [Spot(10 + k, via, k, via.pos) for k in range(3)]
    net = build_network(p, a, [b1], taps, "")
    assert len(set(net.probes.values())) == 3 and len(net.edges) == 4
    for k in range(2):
        ends = {net.probes[10 + k], net.probes[11 + k]}
        edge = next(e for e in net.edges if {e.a, e.b} == ends)
        assert edge.r_ohm == pytest.approx(1.724e-5 * 0.235 / (math.pi * 0.02 * 0.32))
        assert edge.l_h == edge.c_f == 0
    for first, second in ((a, b1), (b1, a)):
        net = build_network(p, first, [], taps, "", sources=[second])
        assert oriented(net, 10) == oriented(net, 11) == (net.probes[10], net.probes[11])
        assert oriented(net, 12) == (net.probes[11], net.probes[12])
        assert net.positions[net.probes[11]] == (*via.pos, 1)
    assert len(build_network(p, a, [b1], [], "").edges) == 3


def test_removed_land_does_not_short_to_another_layer():
    b = coupon(2)
    b.components.append(Component("J", (18, 8), 1))
    a = b.pads[0]
    b1 = b.pads[1] = Pad(
        "P",
        "J",
        "1",
        "SIG",
        (18, 8),
        (0, 1),
        1.4,
        1.4,
        drill=0.4,
        lands=(sh.Polygon(), sh.Point(18, 8).buffer(0.7)),
    )
    b.traces = [trace("T", a.pos, (17.5, 8))]
    p = Project.create(b)
    with pytest.raises(DesignError, match="断路"):
        build_network(p, a, [b1], [], "")
    net = build_network(p, b1, [], [Spot(5, b1, 0, b1.pos)], "")
    assert 5 in net.missing


def test_parallel_paths_survive_reduction_and_edges_start_at_the_source():
    b = coupon()
    left, right = b.pads
    b.traces = [
        trace("north", left.pos, (4, 11), (16, 11), right.pos),
        trace("south", left.pos, (4, 5), (16, 5), right.pos),
    ]
    p = Project.create(b)
    net = build_network(p, right, [left], [], "")
    assert [(e.a, e.b) for e in net.edges] == [(1, 2), (1, 2)]
    assert net.loads[left.ident] == 2
    assert net.edges[0].r_ohm == pytest.approx(net.edges[1].r_ohm)


def test_trace_shoulder_touching_pour_without_crossing_its_centreline():
    b = coupon()
    a, z = b.pads
    b.traces = [trace("T", a.pos, (10, 8), width=0.8)]
    b.regions = [Region("P", "SIG", 0, sh.box(9, 8.2, 19, 10))]
    net = build_network(Project.create(b), a, [z], [], "")
    assert len(net.edges) == 1 and net.edges[0].r_ohm > 0


def test_unloaded_physical_source_still_checks_distant_shorts():
    b = coupon()
    a, z = b.pads
    b.traces = [
        trace("T", a.pos, (10, 1), z.pos),
        Trace("ground", "GND", 0, ((2, 2), (18, 2)), 1),
    ]
    with pytest.raises(DesignError, match="短路"):
        build_network(Project.create(b), a, [], [Spot(1, a, 0, a.pos)], "GND", physical=True)


def test_source_only_does_not_extract_distant_copper(monkeypatch):
    board = coupon()
    left, right = board.pads
    board.traces.append(trace("wire", left.pos, right.pos))
    project = Project.create(board)
    monkeypatch.setattr(pad_network, "MAX_FEATURES", 1)
    net = build_network(project, left, [], [Spot(1, left, 0, left.pos)], "")
    assert net.probes == {1: 1} and not net.edges
    with pytest.raises(DesignError, match="图元"):
        build_network(project, left, [right], [], "")


def test_series_reduction_and_selected_branch_limit(monkeypatch):
    b = coupon()
    a, b1 = b.pads
    b.traces = [trace(str(i), (i, 8), (i + 1, 8)) for i in range(2, 18)]
    p = Project.create(b)
    monkeypatch.setattr(pad_network, "MAX_EDGES", 1)
    assert len(build_network(p, a, [b1], [], "").edges) == 1
    with pytest.raises(DesignError, match="超过"):
        build_network(p, a, [b1], [Spot(1, b.traces[5], 0, (7.3, 8))], "")


def test_total_capacitance_and_rl_match_route_extraction_after_probe_split():
    p = Project.create()
    a, b = p.board.pad("U1.8"), p.board.pad("J4.4")
    line = next(t for t in p.board.traces if t.net == "SDA")
    spec = extract(p, dict(source=a.ident, destination=b.ident))
    net = build_network(p, a, [b], [Spot(2, line, 0, (32.25, 14))], "GND")
    assert len(net.edges) == 2 and net.probes[2] not in (net.source, net.loads[b.ident])
    for attribute in ("r_ohm", "l_h", "c_f"):
        total = sum(getattr(edge, attribute) for edge in net.edges)
        assert total == pytest.approx(spec[attribute], rel=1e-8, abs=1e-20)


@pytest.mark.external
@pytest.mark.skipif(not Path(".work/boards/Loop0.epro2").is_file(), reason="requires Loop0")
def test_easyeda_and_altium_network_agree_across_two_vias():
    from simulform.importer import read_board
    from simulform.scenario import Scenario

    boards = [
        read_board(".work/boards/Loop0.epro2", "4 Charger pack"),
        read_board(".work/boards/Loop0_Charger_Board.PcbDoc"),
    ]
    results = []
    for board in boards:
        project = Project.create(board)
        cases = json.loads(Path("examples/loop0-cases.json").read_text("utf-8-sig"))
        project.cases = [Scenario.from_dict(q) for q in cases]
        network = build_network(project, board.pad("U1.32"), [board.pad("U4.8")], [], "GND")
        assert len(network.edges) == 5
        assert sum(e.l_h == e.c_f == 0 for e in network.edges) == 2
        totals = [sum(getattr(e, k) for e in network.edges) for k in ("r_ohm", "l_h", "c_f")]
        assert totals == pytest.approx((0.05136, 7.444e-9, 9.484e-13), rel=0.002, abs=1e-20)
        results.append(totals)
    assert results[0] == pytest.approx(results[1], rel=0.002, abs=1e-20)
