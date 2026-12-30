"""Check faults on a selected rail even when its shorting net was not selected."""

from pathlib import Path

import pytest
from shapely import box

from simulform.batch import solve_cases
from simulform.board import Board, DesignError, Layer, Pad, Region, Trace, Via
from simulform.copper import GRID, circuit_shorts, physical_copper
from simulform.dc import simulate
from simulform.demo import reference_board, reference_case
from simulform.importer import read_board
from simulform.project import Project
from simulform.scenario import Heat, Load, Scenario, Settings, Source


@pytest.mark.parametrize(
    "kind,feature",
    [
        ("traces", Trace("a", "DATA", 0, ((10.0, 7.0), (10.0, 9.0)), 0.2)),
        ("regions", Region("a", "DATA", 0, box(9, 7.5, 10, 8.5))),
        ("pads", Pad("a", "J3", "1", "DATA", (10, 8), (0,), 1.2, 1.5)),
        ("vias", Via("a", "DATA", (10, 8), 0.5, 0.2, 0, 1)),
    ],
)
def test_short_to_an_unselected_signal_blocks_the_affected_supply(kind, feature):
    b = reference_board()
    getattr(b, kind).append(feature)
    with pytest.raises(DesignError, match=r"L1 \+5V 与 DATA 铜面重叠"):
        simulate(b, reference_case())


def test_short_on_return_and_foreign_net_bridging_both_rails():
    b = reference_board()
    b.traces.append(Trace("t", "CLK", 0, ((9.5, 3.0), (9.5, 6.0)), 0.25))
    with pytest.raises(DesignError, match="GND 与 CLK 铜面重叠"):
        simulate(b, reference_case())
    b.traces.append(Trace("t2", "CLK", 0, ((9.5, 6.0), (9.5, 8.0)), 0.25))
    selected = {"+5V", "GND"}
    pairs = circuit_shorts(b, physical_copper(b, selected), selected)
    assert {(a, z) for a, z, _, _ in pairs} == {("+5V", "CLK"), ("GND", "CLK")}


def test_foreign_short_other_layer_cutout_and_clipped_copper_are_irrelevant():
    b = reference_board()
    b.holes.append(box(12, 8.35, 13, 8.9))
    b.regions.extend(
        [
            Region("a", "A", 0, box(7, 5.5, 8, 6.5)),
            Region("b", "B", 0, box(7.5, 5.5, 9, 6.5)),  # short elsewhere
            Region("c", "C", 1, box(7, 3.0, 9, 8.5)),  # crosses both on L2
            Region("d", "D", 0, box(12.1, 8.41, 12.9, 8.49)),  # inside a cutout
            Region("e", "E", 0, box(-1, -1, -0.5, -0.5)),
            Region("f", "+5V", 0, box(-1, -1, -0.5, -0.5)),  # outside the outline
        ]
    )
    good = simulate(b, reference_case())
    assert 0.039 < good.loads[0].drop_v < 0.041
    assert good.electrical.kcl_error_a < 1e-8


def test_grid_sliver_on_long_trace_is_not_a_short():
    b = reference_board()
    # A single-grid rounding residue can exceed the area cutoff on a long edge.
    b.regions.append(Region("g", "X", 0, box(6, 8.5 - GRID, 22, 9.1)))
    assert simulate(b, reference_case()).loads[0].drop_v == pytest.approx(0.04, abs=1e-6)
    b.regions[-1] = Region("g", "X", 0, box(6, 8.49, 22, 9.1))
    with pytest.raises(DesignError, match="铜面重叠"):
        simulate(b, reference_case())


def test_temperature_limit_precedes_convergence():
    b, c = reference_board(), reference_case(1.5, 0.7)
    cfg = c.settings
    cfg.thermal = True
    cfg.h_top = cfg.h_bottom = 17.6
    cfg.k_board, cfg.k_copper = 0.3, 390
    cfg.tolerance_c = 5.0
    c.heat = [Heat("J2", 1.885)]
    assert simulate(b, c).heat.peak[2] == pytest.approx(498.93, abs=0.2)
    # The next case crosses 500 °C on iteration 2 while meeting the 5 °C
    # residual criterion. Convergence alone must not admit an invalid state.
    c.heat[0].watts = 1.895
    with pytest.raises(DesignError, match="温度越界"):
        simulate(b, c)


@pytest.mark.parametrize("cache_limit, builds", [(0, [0.8, 0.4, 0.8]), (10000, [0.8, 0.4])])
def test_precise_sweep_reuses_only_meshes(monkeypatch, cache_limit, builds):
    from simulform import batch, dc

    created = []
    original = dc.assemble

    def count(board, case, notify):
        created.append(case.settings.mesh_mm)
        return original(board, case, notify)

    monkeypatch.setattr(batch, "MAX_CACHED_COARSE_TRIANGLES", cache_limit)
    monkeypatch.setattr(dc, "assemble", count)
    p = Project(reference_board(), [reference_case(i) for i in (1.0, 2.0, 2.0)])
    p.cases[1].source.volts = 3.3
    p.cases[2].settings.rho20 *= 1.5
    got = []
    assert not solve_cases(p, range(3), lambda _, r: got.append(r.meta))
    assert created == builds + [0.8, 0.4]
    assert [m["loads"][0]["drop_v"] for m in got] == pytest.approx([0.02, 0.04, 0.06])
    assert got[1]["loads"][0]["voltage_v"] == pytest.approx(3.26)
    assert [m["mesh_change"] for m in got] == pytest.approx([0.0] * 3, abs=1e-8)


def test_failed_sweep_drops_both_meshes(monkeypatch):
    from simulform import dc

    builds = []
    original = dc.assemble

    def count(board, case, notify):
        builds.append(case.settings.mesh_mm)
        return original(board, case, notify)

    monkeypatch.setattr(dc, "assemble", count)
    p = Project(reference_board(), [reference_case(i) for i in (1.0, -1.0, 2.0)])
    got = []
    errors = solve_cases(p, range(3), lambda i, _: got.append(i))
    assert set(errors) == {1} and got == [0, 2]
    assert builds == [0.8, 0.4, 0.8, 0.4]


def test_large_precise_step_keeps_requested_result_without_false_zero_change():
    b = reference_board()
    p = Project(b, [reference_case(mesh=h) for h in (0.4, 20.0, 11.0, 10.0)])
    results = {}
    assert not solve_cases(p, range(len(p.cases)), lambda i, r: results.update({i: r.meta}))
    for i in (1, 2):
        m = results[i]
        exact = simulate(b, p.cases[i])
        assert m["triangles"] == len(exact.network.area)
        assert m["loads"][0]["drop_v"] == pytest.approx(exact.loads[0].drop_v)
        assert m["mesh_change"] is None
        assert any("10 mm" in note and "未评估" in note for note in m["notes"])
    # A genuinely refined straight strip can give the same exact voltage.
    for i in (0, 3):
        assert results[i]["mesh_change"] == pytest.approx(0, abs=1e-8)
        assert not results[i]["notes"]


def test_different_requested_steps_can_produce_identical_triangles():
    b = Board("tiny", "test", [Layer("Top", 35.0)], box(-1, -1, 4, 4))
    for i, net in enumerate(("+5V", "GND"), 1):
        for j, x in enumerate((0.0, 1.5), 1):
            b.pads.append(Pad(f"J{j}.{i}", f"J{j}", str(i), net, (x, i), (0,), 1.0, 0.5))
        b.regions.append(Region(net, net, 0, box(0.4, i - 0.125, 1.1, i + 0.125)))
    p = Project(b.finish(), [reference_case(mesh=1.0)])
    results = []
    assert not solve_cases(p, [0], lambda i, r: results.append(r.meta))
    [m] = results
    assert m["triangles"] == 4 and m["mesh_change"] is None
    assert any("单元数未增加（4 → 4）" in note for note in m["notes"])


CARD = Path(".work/boards/PCB_Business_Card.PcbDoc")


@pytest.mark.external
@pytest.mark.skipif(not CARD.is_file(), reason="requires the original NFC card fixture")
def test_nfc_overlapping_coil_nets_do_not_invalidate_independent_vdd_loop():
    b = read_board(CARD)

    def circuit(src, dst):
        return Scenario(
            "NFC",
            Source((src,), ("IC1.2",), 1),
            [Load("test", (dst,), ("C2.1",), 0.1)],
            settings=Settings(mesh_mm=0.15),
        )

    with pytest.raises(DesignError, match=r"L1 Net\*_1 与 Net\*_0 铜面重叠"):
        simulate(b, circuit("IC1.8", "*.1"))
    # KiPI at the same 0.15 mm step, 100 mA and the default copper resistivity.
    result = simulate(b, circuit("IC1.7", "C2.2"))
    assert result.loads[0].drop_v == pytest.approx(0.0158904138, abs=2e-6)
    assert result.electrical.kcl_error_a < 1e-8


@pytest.mark.parametrize("precise", [False, True])
def test_a_drill_larger_than_an_active_pad_cannot_be_an_electrode(precise):
    from simulform.kipi import exchange

    board = Board(
        "covered terminal", "test", [Layer("Top", 35, 0.965), Layer("Bottom", 35)], box(-3, -3, 6, 6)
    )
    board.pads.extend(
        [
            Pad("small", "U14", "W7", "V", (0, 0), (0,), 0.2286, 0.2286, kind="oval"),
            Pad("other", "J", "1", "V", (0, 0), (1,), 1, 1),
            Pad("gnd", "J", "2", "GND", (3, 0), (0,), 1, 1),
        ]
    )
    board.vias.append(Via("via", "V", (0, 0), 0.4, 0.29972, 0, 1))
    case = Scenario(
        "hole",
        Source(("J.1",), ("J.2",)),
        [Load("load", ("U14.W7",), ("J.2",), 0.1)],
        settings=Settings(precise=precise, plating_um=20, rho20=1.724e-8),
    )
    for solve in [simulate, exchange]:
        with pytest.raises(DesignError, match=r"U14\.W7.*L1.*没有可接触的铜面"):
            solve(board.finish(), case)
    # The same barrel may make a valid connection to a larger pad.
    board.pads[0] = Pad("small", "U14", "W7", "V", (0, 0), (0,), 0.6, 0.6, kind="oval")
    board.__dict__.pop("by_id", None)
    good = simulate(board.finish(), case)
    assert abs(good.electrical.branch_current[0]) == pytest.approx(0.1)


def test_bonded_terminal_must_not_hide_a_pin_removed_by_a_board_cutout():
    b = reference_board()
    c = reference_case()
    b.pads.append(Pad("gone", "J1", "3", "+5V", (7, 10), (0,), 0.3, 0.3))
    b.__dict__.pop("by_id", None)
    b.holes.append(box(6.6, 9.6, 7.4, 10.4))
    c.source.positive = ("J1.1", "J1.3")
    with pytest.raises(DesignError, match=r"J1\.3.*没有可接触的铜面"):
        simulate(b, c)
    c.source.positive = ("J1.1",)
    assert simulate(b, c).loads[0].drop_v == pytest.approx(0.04, abs=1.0e-6)
