"""Independent load ramp, coupled port, and physical point checks."""

import json

import numpy as np
import pytest
from scipy.linalg import expm
from shapely import box

from simulform.board import Board, DesignError, Layer, Pad, Via
from simulform.dc import simulate
from simulform.demo import reference_board
from simulform.project import Project
from simulform.results import Run
from simulform.scenario import Link, Load, Scenario, Source
from simulform.signals import power_probe
from simulform.signals.power_probe import power_capture


def _solve(project):
    return Run.from_result(project, project.index, simulate(project.board, project.case))


def _pad(board, name):
    pad = board.pad(name)
    return pad, board.terminal_layer(pad), pad.pos


def test_two_strips_rc_and_global_voltage_reference(tmp_path, monkeypatch):
    project = Project.create(reference_board())
    run = _solve(project)
    board = project.board
    points = [_pad(board, name) for name in ("J1.1", "J1.2", "J2.1", "J2.2")]
    points += [(board.regions[0], 0, (x, 8)) for x in (8, 18)]
    monkeypatch.setattr(power_probe, "assemble", lambda *_: pytest.fail("unexpected remesh"))
    tau = sum(run.meta["port_resistance_ohm"][0]) * 10e-6
    c, reasons = power_capture(project, run, points, rise_s=tau)
    assert all(reasons) and len(reasons) == len(points)
    p = c.info["power_probe"]
    assert p["reference"] == ["J1.2"]
    assert p["tau_s"] == pytest.approx([2e-7], abs=1e-13)
    assert c.x[-1] == p["duration_s"]
    # Unit ramp with duration tau. At the end of that ramp i(tau) = 1/e A.
    t = np.maximum(0, c.x - p["delay_s"]) / tau
    expected = np.where(t <= 1, t - 1 + np.exp(-t), 1 - (np.e - 1) * np.exp(-t))
    np.testing.assert_allclose(c.values["I源"], expected, atol=1e-13)
    assert c.units["I源"] == "A"
    assert np.all(c.values["P1"] == 5) and np.all(c.values["P2"] == 0)
    np.testing.assert_allclose(c.values["P3"], 5 - expected * 0.01, atol=1e-9)
    np.testing.assert_allclose(c.values["P4"], expected * 0.01, atol=1e-9)
    for i, x in enumerate((8, 18), 5):
        end = run.probe(x, 8, 0)["volts"]
        np.testing.assert_allclose(c.values[f"P{i}"], 5 + expected * (end - 5), atol=1e-11)
    assert c.values["P5"][-1] > c.values["P6"][-1] > c.values["P3"][-1]
    c.export(tmp_path)
    assert json.loads((tmp_path / "capture.json").read_text("utf8"))["info"]["power_probe"] == p


def test_shared_copper_and_return_match_independent_matrix_exponential():
    board = Board("ports", "test", [Layer("Top", 35)], box(-1, -1, 13, 1))
    for i, pin in enumerate("SGXABR"):
        board.pads.append(Pad(pin, "J", str(i), pin, (2 * i, 0), (0,), 1, 1))
    case = Scenario(
        "shared",
        Source(("S",), ("G",)),
        [Load("a", ("A",), ("R",), 1.0), Load("b", ("B",), ("R",), 0.7)],
        [
            Link("common", "S", "X", 0.02),
            Link("a", "X", "A", 0.02),
            Link("b", "X", "B", 0.08),
            Link("return", "R", "G", 0.01),
        ],
    )
    project = Project(board.finish(), [case])
    points = [_pad(board, name) for name in "XABR"]
    rise = 1e-7
    c, _ = power_capture(project, _solve(project), points, rise_s=rise, duration_s=7e-6)
    # Direct integral of the ramp over the coupled two-port ODE, without modal decomposition.
    rc = 1e-5 * np.array([[0.05, 0.03], [0.03, 0.11]])
    inv = np.linalg.inv(rc)
    bias = np.array([1.0, 0.7])
    delay = c.info["power_probe"]["delay_s"]
    for t in (rise / 2, rise, 3e-7, 2e-6, 5e-6):
        k = int(np.argmin(abs(c.x - (delay + t))))
        actual = c.x[k] - delay
        span = min(actual, rise)
        i, j = (span * bias - rc @ (expm(-inv * (actual - span)) - expm(-inv * actual)) @ bias) / rise
        common = 5 - 0.02 * (i + j)
        expected = [common, common - 0.02 * i, common - 0.08 * j, 0.01 * (i + j), i + j]
        assert [v[k] for v in c.values.values()] == pytest.approx(expected, abs=1e-11)


def test_hot_run_roundtrip_trace_via_plane_and_cache(tmp_path, monkeypatch):
    project = Project.create()
    board = project.board
    _solve(project).save(tmp_path)
    run = Run.load(tmp_path)
    assert "sheet_temperature" in run.fields
    trace = next(q for q in board.traces if (22, 32) in q.points)
    via = next(q for q in board.vias if q.ident == "V1")
    points = [
        _pad(board, "J2.1"),
        (trace, 0, (25, 32)),
        (trace, 0, (35, 32)),
        (via, 0, via.pos),
        (via, 1, via.pos),
        (board.regions[0], 1, (30, 30)),
        _pad(board, "J3.2"),
        _pad(board, "C1.1"),
    ]
    cache = {}
    c, reasons = power_capture(project, run, points, cache=cache)
    assert len(c.values) == len(points) + 1, reasons
    assert c.values["I源"][-1] == pytest.approx(1, abs=1e-11)
    assert c.values["P1"][-1] == pytest.approx(run.meta["loads"][0]["positive_v"], abs=1e-11)
    assert c.values["P7"][-1] == pytest.approx(run.meta["loads"][1]["negative_v"], abs=1e-11)
    for k in (2, 3, 6, 8):
        _, layer, xy = points[k - 1]
        assert c.values[f"P{k}"][-1] == pytest.approx(run.probe(*xy, layer)["volts"], abs=1e-11)
    assert c.values["P2"][-1] > c.values["P3"][-1]
    barrel = next(b for b in run.meta["branches"] if b["id"] == via.ident and b["start"] == 1)
    assert c.values["P4"][-1] - c.values["P5"][-1] == pytest.approx(barrel["drop_v"], abs=1e-11)
    monkeypatch.setattr(power_probe, "assemble", lambda *_: pytest.fail("unexpected remesh"))
    raw, _ = power_capture(
        project, run, points[::-1], cache=cache, capacitance_f=0, rise_s=1e-6, duration_s=1e-5
    )
    expected = np.clip((raw.x - 1e-6) / 1e-6, 0, 1)
    np.testing.assert_allclose(raw.values["I源"], expected, atol=1e-13)
    assert raw.values["P1"][-1] == pytest.approx(c.values["P8"][-1], abs=1e-11)


def test_missing_points_are_omitted_without_renumbering_or_cross_layer_fallback():
    board = reference_board()
    island = Via("X", "+5V", (12, 6), 0.5, 0.3, 0, 1)
    board.vias.append(island)
    project = Project.create(board)
    project.case.settings.plating_um = 20
    run = _solve(project)
    point = _pad(board, "J2.1")
    points = [
        (island, 0, island.pos),
        point,
        (board.regions[0], 1, (10, 8)),
        _pad(board, "J2.2"),
        (board.regions[0], 0, (10, 4)),
    ]
    c, reasons = power_capture(project, run, points)
    assert len(reasons) == 5 and all(reasons)
    assert set(c.values) == {"P2", "P4", "I源"}
    assert c.values["P2"][-1] > 4.9 and c.values["P4"][-1] < 0.02


def test_single_port_uses_correct_via_wall_without_planar_mesh(tmp_path, monkeypatch):
    board = Board("barrel", "test", [Layer("top", 35, 0.965), Layer("bottom", 35)], box(0, 0, 8, 4))
    for layer in (0, 1):
        board.pads.append(Pad(f"P{layer}", "J", str(layer), "V", (2, 2), (layer,), 1, 1))
    board.pads.append(Pad("G", "J", "G", "G", (6, 2), (0,), 1, 1))
    via = Via("via", "V", (2, 2), 0.5, 0.3, 0, 1)
    board.vias.append(via)
    case = Scenario("vertical", Source(("P0",), ("G",)), [Load("load", ("P1",), ("G",), 1)])
    project = Project(board.finish(), [case])
    _solve(project).save(tmp_path)
    run = Run.load(tmp_path)
    assert not run.meta["triangles"]
    monkeypatch.setattr(power_probe, "assemble", lambda *_: pytest.fail("unexpected remesh"))
    c, _ = power_capture(project, run, [(via, k, via.pos) for k in (0, 1)])
    assert np.all(c.values["P1"] == 5)
    assert c.values["P2"][-1] == pytest.approx(5 - run.meta["branches"][0]["drop_v"], abs=1e-12)


def test_unavailable_empty_stale_invalid_and_cancelled_cases():
    project = Project.create(reference_board())
    points = [_pad(project.board, "J2.1")]
    run = _solve(project)
    assert power_capture(project, None, points)[0] is None
    assert power_capture(project, run, []) == (None, [])
    with pytest.raises(DesignError, match="取消"):
        power_capture(project, run, points, cancel=lambda: True)
    with pytest.raises(DesignError, match="上升时间"):
        power_capture(project, run, points, rise_s=1e-5, duration_s=1e-6)
    project.index = 0
    assert power_capture(project, run, points)[0] is None
    empty, reasons = power_capture(project, _solve(project), points)
    assert empty is None and "空载" in reasons[0]
