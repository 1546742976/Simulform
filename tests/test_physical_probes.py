"""Physical pin identity, side-specific plated-hole voltage and isolated copper."""

import csv
import json
from math import pi

import numpy as np
import pytest
from shapely import box

from simulform.board import Board, Component, DesignError, Layer, Pad, Trace, Via
from simulform.dc import simulate
from simulform.measure import expected, template
from simulform.project import Project
from simulform.results import Run, export_reports
from simulform.scenario import Load, Scenario, Settings, Source


def coupon(side=0):
    """One ampere crosses the H1 barrel from top to bottom. H2 is an isolated ring."""
    board = Board("Probe coupon", "test", [Layer("Top", 35, 0.965), Layer("Bottom", 35)], box(0, 0, 12, 9))
    for ref, x, face in (("J1", 1, 0), ("J2", 11, 1)):
        board.components.append(Component(ref, (x, 4), face))
        board.pads.append(Pad(ref + "P", ref, "1", "V", (x, 4), (face,), 1, 1))
        board.pads.append(Pad(ref + "G", ref, "2", "GND", (x, 1), (0,), 1, 1))
    for ref, y in (("H1", 4), ("H2", 7)):
        board.components.append(Component(ref, (6, y), side))
        board.pads.append(Pad(ref + "P", ref, "1", "V", (6, y), (0, 1), 1.5, 1.5, kind="oval", drill=0.5))
    board.pads.append(Pad("SMT", "X1", "1", "V", (9, 7), (0,), 1, 1))
    board.traces.extend(
        [
            Trace("feed1", "V", 0, ((1, 4), (6, 4)), 0.8),
            Trace("feed2", "V", 1, ((6, 4), (11, 4)), 0.8),
            Trace("return", "GND", 0, ((11, 1), (1, 1)), 0.8),
        ]
    )
    case = Scenario(
        "1 A",
        Source(("J1.1",), ("J1.2",), 5.0),
        [Load("load", ("J2.1",), ("J2.2",), 1.0)],
        settings=Settings(mesh_mm=0.25, plating_um=20, rho20=1.724e-8),
        probes=["J1P", "J2P", "H1.1", "H1P", "H2.1", "X1.1"],
    )
    p = Project(board.finish(), [case])
    result = simulate(board, case)
    return result, Run.from_result(p, 0, result)


def test_probe_in_long_triangle_next_to_dense_mesh():
    # The triangle containing the point has 48 other centroids closer to it.
    # These small, disconnected triangles on the other side of y=0 stay empty.
    triangles = [[[0, 0], [6, 0], [0, 1]]]
    for i in range(48):
        x = 0.01 * i
        triangles.append([[x, -0.05], [x + 0.005, -0.05], [x, -0.01]])
    n = len(triangles)
    run = Run(
        dict(nets=["VCC", "GND"]),
        dict(
            xy=np.array(triangles, dtype=float),
            layers=np.zeros(n, dtype=int),
            net=np.array([0] + [1] * (n - 1)),
            volts=np.tile([5.0, 4.4, 4.0], (n, 1)),
            drop=np.tile([0, 600, 1000], (n, 1)),
            density=np.zeros(n),
            loss=np.zeros(n),
        ),
    )
    hit = run.probe(0.06, 0.01, 0)
    assert hit and hit["net"] == "VCC"
    assert hit["volts"] == pytest.approx(4.984)
    assert hit["drop_mv"] == pytest.approx(16)
    assert run.probe(0.06, -0.005, 0) is None
    assert run.probe(0.06, 0.01, 1) is None
    assert run.probe(6, 0, 0)["volts"] == pytest.approx(4.4)


def test_display_name_and_internal_id_refer_to_one_physical_pin(tmp_path):
    _, run = coupon()
    pins = run.meta["probes"]
    assert len(pins) == len({p["id"] for p in pins}) == 7
    for name, ident in (("J1.1", "J1P"), ("J2.1", "J2P"), ("H1.1", "H1P")):
        assert expected(run, "pin", name) == expected(run, "pin", ident)
    assert expected(run, "pin", "J1.1") == (5, "V")
    rows = [r["point"] for r in template([run]) if r["metric"] == "pin"]
    assert len(rows) == len(set(rows)) == 5
    export_reports(tmp_path, [run])
    with (tmp_path / "case-01" / "probes.csv").open(encoding="utf-8-sig", newline="") as f:
        exported = list(csv.DictReader(f))
    assert len(exported) == len({row["id"] for row in exported}) == 7


@pytest.mark.parametrize("side", [0, 1])
def test_plated_hole_probe_uses_component_side_branch_node(side, tmp_path):
    result, run = coupon(side)
    e = result.electrical
    barrel = next(b for b in result.network.branches if b.ident == "H1P")
    top, bottom = e.volts[[barrel.a, barrel.b]]
    # One millimetre centre-to-centre, 20 µm plating, 0.5 mm finished hole.
    assert top - bottom == pytest.approx(1.724e-5 / (pi * 0.02 * 0.52), abs=1e-10)
    assert run.probe(6, 4, side) is None  # the drill centre is not a copper triangle
    pin = next(p for p in run.meta["probes"] if p["id"] == "H1P")
    assert pin["layer"] == side + 1
    assert pin["volts"] == pytest.approx((top, bottom)[side], abs=1e-11)
    text = export_reports(tmp_path, [run]).read_text("utf8")
    data = json.loads(text.split('<script type="application/json" id="model">')[1].split("</script>")[0])
    shown = next(p for p in data["scenes"][0]["pins"] if p["id"] == "H1P")
    assert shown["layer"] == side + 1 and shown["volts"] == pin["volts"]
    with (tmp_path / "case-01/probes.csv").open(encoding="utf-8-sig", newline="") as f:
        row = next(p for p in csv.DictReader(f) if p["id"] == "H1P")
    assert int(row["layer"]) == side + 1 and float(row["volts"]) == pin["volts"]


def test_isolated_ring_and_surface_pad_have_no_fictitious_voltage(tmp_path):
    result, run = coupon(1)
    ring = next(b for b in result.network.branches if b.ident == "H2P")
    assert np.isnan(result.electrical.volts[[ring.a, ring.b]]).all()
    assert run.probe(6.5, 7, 1) is None
    assert run.probe(9, 7, 0) is None
    for name in ("H2.1", "X1.1"):
        pin = next(p for p in run.meta["probes"] if p["pin"] == name)
        assert pin["volts"] is None
        with pytest.raises(DesignError):
            expected(run, "pin", name)
    export_reports(tmp_path, [run])
    with (tmp_path / "case-01/probes.csv").open(encoding="utf-8-sig", newline="") as f:
        isolated = [p for p in csv.DictReader(f) if p["pin"] in ("H2.1", "X1.1")]
    assert len(isolated) == 2 and all(not row["volts"] for row in isolated)


def test_barrel_only_current_has_no_planar_density(tmp_path):
    board = Board("Vertical only", "test", [Layer("Top", 35, 0.965), Layer("Bottom", 35)], box(0, 0, 8, 4))
    for k in (0, 1):
        board.pads.append(Pad(f"P{k}", "J", str(k), "V", (2, 2), (k,), 1, 1))
    board.pads.append(Pad("G", "J", "G", "GND", (6, 2), (0,), 1, 1))
    board.vias.append(Via("V1", "V", (2, 2), 0.5, 0.3, 0, 1))
    case = Scenario(
        "Vertical",
        Source(("P0",), ("G",)),
        [Load("load", ("P1",), ("G",), 1)],
        settings=Settings(plating_um=20),
    )
    project = Project(board.finish(), [case])
    run = Run.from_result(project, 0, simulate(board, case))
    assert run.meta["triangles"] == 0
    export_reports(tmp_path, [run])
    with (tmp_path / "comparison.csv").open(encoding="utf-8-sig", newline="") as f:
        [row] = list(csv.DictReader(f))
    assert row["max_a_mm2"] == ""
    assert float(row["max_barrel_a_mm2"]) == pytest.approx(1.0 / (pi * 0.02 * 0.32))
