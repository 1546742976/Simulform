"""Multi-terminal sheet reduction, reference selection and signed return currents."""

from dataclasses import replace
from pathlib import Path

import numpy as np
import pytest
import shapely as sh

from simulform.board import Board, DesignError, Layer, Pad, Region, Trace, Via
from simulform.dc import simulate
from simulform.demo import reference_board
from simulform.project import Project
from simulform.signals import pad_return
from simulform.signals.pad_return import build_return
from simulform.signals.pointwaves import Spot


def strip():
    b = Board("strip", "test", [Layer("L1", 35)], sh.box(0, 0, 22, 12))
    b.pads = [Pad(name, "", "", "GND", (x, 6), (0,), 2, 2) for x, name in [(2, "A"), (20, "B")]]
    b.traces = [Trace("T", "GND", 0, ((2, 6), (20, 6)), 1)]
    return b


def at(n, pin):
    return Spot(n, pin, pin.layers[0], pin.pos)


def test_signed_trace_current_and_temperature_without_ground_shortcuts():
    b = strip().finish()
    p = Project.create(b)
    wire = b.traces[0]
    a, b2 = b.pads
    spots = [at(1, a), at(2, b2), Spot(3, wire, 0, (11, 6.3))]
    model = build_return(p, [a, b2, a], spots)
    assert model.terminals == {"A": 0, "B": 1}
    expected = 1.724e-5 * 16 / 0.035
    assert 1 / model.conductance[0, 0] == pytest.approx(expected, rel=1e-6)
    # 2 A flows from terminal B back to A, against the CAD direction.
    v = np.array([0.0, 2 * expected])
    assert [x @ v for x in model.voltages.values()] == pytest.approx([0.0, 2 * expected, expected])
    assert [x @ v for x in model.currents.values()] == pytest.approx([-2.0, 2.0, -2.0])
    assert "起点" in model.directions[3]
    # Reordering the ports or shifting the voltage datum should not change I.
    swapped = build_return(p, [b2, a], spots)
    assert swapped.currents[3] @ (v[::-1] + 12) == pytest.approx(-2)
    p.case.settings.temperature_c = 120.0
    hot = build_return(p, [a, b2])
    assert model.conductance[1, 1] / hot.conductance[1, 1] == pytest.approx(1.393)


def test_three_ports_shared_plane_matches_dc_via_currents_and_reuses_mesh(monkeypatch):
    p = Project.create()
    b = p.board
    p.case.settings.thermal = False
    source, first, second = [b.pad(pin) for pin in ("J1.2", "J2.2", "J3.2")]
    result = simulate(b, p.case)
    model = build_return(p, [source, first, second])
    y = model.conductance
    assert np.array_equal(y, y.T)
    np.testing.assert_allclose(y.sum(axis=1), 0, atol=1e-10)
    assert y[1, 2] < 0 and np.linalg.eigvalsh(y[1:, 1:]).min() > 0
    amps = np.array([load.amps for load in p.case.loads])
    v = np.r_[0, np.linalg.solve(y[1:, 1:], amps)]
    assert v[1:] == pytest.approx([load.negative_v for load in result.loads], abs=1e-10)
    assert y @ v == pytest.approx([-amps.sum(), *amps])
    assert np.linalg.inv(y[1:, 1:])[0, 1] > 0  # Positive shared return impedance.

    def forbidden(*args, **kwargs):
        pytest.fail("Changing only probes should not mesh or factor again")

    monkeypatch.setattr(pad_return, "mesh_contacts", forbidden)
    monkeypatch.setattr(pad_return, "splu", forbidden)
    via = b.vias[1]
    sampled = model.resample(
        [
            Spot(1, b.regions[0], 1, (29, 15)),
            Spot(2, via, 0, via.pos),
            Spot(3, b.traces[0], 0, (9, 19)),
            at(4, second),
        ]
    )
    assert not sampled.missing and not model.voltages
    assert 0 < sampled.voltages[1] @ v < max(v)
    assert 1 not in sampled.currents
    barrel = next(q for q in result.branches() if q["id"] == via.ident and q["start"] == 1)
    assert sampled.currents[2] @ v == pytest.approx(barrel["current_a"], abs=1e-9)
    assert sampled.currents[3] @ v == pytest.approx(-amps.sum(), abs=1e-9)
    assert sampled.currents[4] @ v == pytest.approx(amps[1], abs=1e-9)
    assert "L1 向 L2" in sampled.directions[2]


def test_holes_change_return_resistance_and_cut_is_detected():
    def make(slot):
        b = strip()
        b.traces = []
        b.regions = [Region("sheet", "GND", 0, sh.box(2, 3, 20, 9))]
        if slot:
            b.holes = [slot]
        p = Project.create(b.finish())
        return build_return(p, b.pads, [Spot(3, b.regions[0], 0, (11, 5))])

    plain = make(None)
    slot = make(sh.box(10, 2, 12, 8))
    assert slot.conductance[0, 0] < 0.8 * plain.conductance[0, 0]
    assert 3 in slot.missing and 3 not in slot.voltages
    with pytest.raises(DesignError, match="回流断路"):
        make(sh.box(10, 2, 12, 10))


def test_disconnected_probe_does_not_join_return_or_invalidate_other_probes():
    b = strip()
    remote = Pad("C", "", "", "GND", (4, 10), (0,), 1, 1)
    b.pads.append(remote)
    p = Project.create(b.finish())
    a, b2, _ = b.pads
    model = build_return(p, [a, b2], [at(1, a), at(2, remote), at(3, replace(a)), Spot(4, a, 2, a.pos)])
    assert model.missing.keys() == {2, 3, 4}
    assert model.voltages.keys() == {1}
    with pytest.raises(DesignError, match="回流断路"):
        build_return(p, [a, b2, remote])
    with pytest.raises(DesignError, match="信号断路"):
        build_return(p, [a, b2, remote], label="信号")
    with pytest.raises(DesignError, match="当前板图"):
        build_return(p, [replace(a), b2])


def test_two_parallel_vias_no_sheet_and_per_layer_signed_current():
    b = Board("vias", "test", [Layer("t", 35, 0.965), Layer("b", 35)], sh.box(-2, -2, 6, 3))
    for i, d in enumerate([0.3, 0.14]):
        b.pads.append(Pad(f"p{i}", "", "", "GND", (1, 0), (i,), 4, 1))
        b.vias.append(Via(f"v{i}", "GND", (2 * i, 0), 0.6, d, 0, 1))
    p = Project.create(b.finish())
    p.case.settings.plating_um = 20
    spots = [at(1, b.vias[0]), at(2, b.vias[1]), Spot(3, b.vias[1], 1, b.vias[1].pos)]
    m = build_return(p, b.pads, spots)
    direct = np.array([np.pi * 0.02 * (v.drill + 0.02) / 1.724e-5 for v in b.vias])
    assert m.conductance[0, 0] == pytest.approx(direct.sum())
    assert m.voltages[1] == pytest.approx([1, 0])
    assert m.voltages[3] == pytest.approx([0, 1])
    assert m.currents[1] == pytest.approx([direct[0], -direct[0]])
    assert m.currents[2] == pytest.approx([direct[1], -direct[1]])
    assert m.currents[3] == pytest.approx(m.currents[2])


def test_one_port_and_merged_ports_have_zero_drop():
    b = strip()
    a, b2 = b.pads
    alias = replace(a, ident="shorted")
    b.pads.append(alias)
    p = Project.create(b.finish())
    single = build_return(p, [a, a])
    assert single.terminals == {"A": 0}
    assert np.array_equal(single.conductance, [[0.0]])
    assert single.resample([at(1, b2)]) is None
    merged = build_return(p, [a, alias], [at(1, b2), at(2, alias), Spot(3, b.traces[0], 0, (11, 6))])
    assert merged.terminals == {"A": 0, "shorted": 0}
    assert merged.voltages[1] == pytest.approx([1])
    assert merged.currents[2] == pytest.approx([0])
    assert merged.currents[3] == pytest.approx([0])
    assert merged.resample([at(1, a)]).voltages[1] == pytest.approx([1])


def test_reference_case_without_dense_cache_and_invalid_inputs(monkeypatch):
    b = reference_board()
    p = Project.create(b)
    a, b2 = b.pad("J1.2"), b.pad("J2.2")
    monkeypatch.setattr(pad_return, "_CACHE_BYTES", 0)
    m = build_return(p, [a, b2], [at(1, b2)])
    assert m.conductance[1, 1] == pytest.approx(100)
    assert m.voltages[1] == pytest.approx([0, 1])
    moved = m.resample([at(1, a), at(3, b2)])
    assert moved.voltages[1] == pytest.approx([1, 0])
    assert moved.voltages[3] == pytest.approx([0, 1])
    assert moved.currents[1] == pytest.approx([100, -100])
    assert moved.currents[3] == pytest.approx([-100, 100])
    assert moved.resample([Spot(2, b.regions[1], 0, (13, 4))]) is None
    with pytest.raises(DesignError, match="取消"):
        build_return(p, [a, b2], cancel=lambda: True)
    with pytest.raises(DesignError, match="回流焊盘"):
        build_return(p, [])
    with pytest.raises(DesignError, match="同一"):
        build_return(p, [a, b.pad("J2.1")])
    p.case.settings.precise = True
    p.case.settings.rho20 = None
    with pytest.raises(DesignError, match="铜电阻率"):
        build_return(p, [a, b2])


def test_one_ground_pin_still_checks_short_to_a_different_supply():
    b = strip()
    b.traces.append(Trace("X", "VDD", 0, ((11, 3), (11, 9)), 1))
    with pytest.raises(DesignError, match="铜面重叠"):
        build_return(Project.create(b.finish()), [b.pads[0]])


def test_branch_cut_current_agrees_with_ports_and_has_no_ambiguous_junction_reading():
    b = strip()
    c = Pad("C", "", "", "GND", (11, 10), (0,), 1, 1)
    b.pads.append(c)
    branch = Trace("fork", "GND", 0, (c.pos, (11, 6)), 0.4)
    b.traces.append(branch)
    trunk = b.traces[0]
    p = Project.create(b.finish())
    points = [
        Spot(1, trunk, 0, (5, 6)),
        Spot(2, trunk, 0, (15, 6.1)),
        Spot(3, branch, 0, (11, 8)),
        Spot(4, trunk, 0, (11, 6)),
    ]
    model = build_return(p, b.pads, points)
    assert 4 in model.voltages and 4 not in model.currents
    for first, second in [(1.0, 2.0), (1.0, -2.0)]:
        v = np.r_[0, np.linalg.solve(model.conductance[1:, 1:], [first, second])]
        assert model.currents[1] @ v == pytest.approx(-first - second)
        assert model.currents[2] @ v == pytest.approx(-first)
        assert model.currents[3] @ v == pytest.approx(second)


def test_cancel_after_copper_union_stops_before_factorization(monkeypatch):
    p = Project.create(strip().finish())
    checks = iter([False, True])
    monkeypatch.setattr(pad_return, "splu", lambda *_: pytest.fail("Cancelled mesh must not be factored"))
    with pytest.raises(DesignError, match="取消"):
        build_return(p, p.board.pads, cancel=lambda: next(checks))


@pytest.mark.external
@pytest.mark.skipif(
    not all(Path(".work/boards", name).is_file() for name in ("Loop0.epro2", "Loop0_Charger_Board.PcbDoc")),
    reason="requires Loop0 in both EasyEDA and Altium formats",
)
def test_easyeda_and_altium_return_sheet_agree_for_charger():
    from simulform.importer import read_board

    bs = [
        read_board(".work/boards/Loop0.epro2", "4 Charger pack"),
        read_board(".work/boards/Loop0_Charger_Board.PcbDoc"),
    ]
    results = []
    for board in bs:
        pads = [board.pad(x) for x in ("J1.A1B12", "J1.B1A12", "J1.1")]
        p = Project.create(board)
        p.case.settings.precise = False
        model = build_return(p, pads)
        results.append(model.conductance)
    np.testing.assert_allclose(results[0], results[1], rtol=0.002)
