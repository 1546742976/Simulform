import math
from pathlib import Path

import pytest

from simulform.board import DesignError
from simulform.project import Project
from simulform.signals.field import C0, microstrip, section
from simulform.signals.lab import recipe, run_lab
from simulform.signals.ngspice import find_engine
from simulform.signals.route import extract, route_options


def test_quasistatic_cross_section():
    m = microstrip(1, 0.5, 0.035, 4.2)
    assert abs(m.impedance - 48.61) < 0.01
    loose = section(1, 0.5, 0.035, 4.2, resolution=12)
    fine = section(1, 0.5, 0.035, 4.2, resolution=28)
    assert abs(fine.odd.impedance - m.impedance) < 0.15
    assert abs(fine.odd.impedance - loose.odd.impedance) < 0.4
    assert fine.odd.velocity == pytest.approx(1.0 / math.sqrt(fine.odd.c_f_m * fine.odd.l_h_m))
    inner = section(0.18, 0.15, 0.018, 4.1, 0.2, 0.15)
    for q in (inner.odd, inner.even):
        assert q.er_eff == pytest.approx(4.1, abs=1.0e-9)
        assert q.velocity == pytest.approx(C0 / math.sqrt(4.1))
    pair = section(0.2, 0.1, 0.018, 4.1, 0.15)
    wide = section(0.2, 0.1, 0.018, 4.1, 0.8)
    assert pair.zdiff < wide.zdiff and pair.even.impedance > wide.even.impedance


def test_demo_and_guards():
    project = Project.create()
    pins = route_options(project.board)["SDA"]
    spec = dict(source=pins[0].ident, destination=pins[-1].ident)
    route = extract(project, spec)
    assert route["length_mm"] == pytest.approx(12.146, abs=0.0006)
    assert route["coverage_pct"] == pytest.approx(100.0)
    assert route["z0"] == pytest.approx(60.03, rel=0.01)
    assert route["r_ohm"] == pytest.approx(0.02601, rel=0.001)
    assert route["via_count"] == 0
    with pytest.raises(DesignError, match="同一信号"):
        extract(project, dict(spec, destination="J1.1"))
    with pytest.raises(DesignError, match="板图"):
        extract(project, dict(spec, fingerprint="unexpected"))
    project.board.traces = [t for t in project.board.traces if t.net != "SDA"]
    with pytest.raises(DesignError, match="走线"):
        extract(project, spec)


def test_route_used_and_saved(tmp_path):
    try:
        find_engine()
    except DesignError:
        pytest.skip("ngspice required")
    p = Project.create()
    data = recipe("i2c")
    ref = run_lab(data, p)
    data["routes"] = {"SDA": {"source": "U1.8", "destination": "J4.4"}}
    p.analysis["experiments"] = [data]
    file = tmp_path / "板上信号.sform"
    p.save(file)
    proj = Project.load(file)
    c = run_lab(proj.analysis["experiments"][0], proj)
    assert c.info["measurements"]["rise_s"] > ref.info["measurements"]["rise_s"] + 3.0e-9
    assert c.info["routes"]["SDA"]["source"] == "U1.8"
    assert c.export(tmp_path).exists()
    with pytest.raises(DesignError, match="PCB 工程"):
        run_lab(data)


@pytest.mark.external
@pytest.mark.skipif(not Path(".work/boards/Loop0.epro2").is_file(), reason="requires Loop0")
def test_two_formats_same_track():
    import json

    from simulform.importer import read_board
    from simulform.scenario import Scenario

    boards = [
        read_board(".work/boards/Loop0.epro2", "4 Charger pack"),
        read_board(".work/boards/Loop0_Charger_Board.PcbDoc"),
    ]
    routes = []
    for b in boards:
        p = Project.create(b)
        p.cases = [
            Scenario.from_dict(q)
            for q in json.loads(Path("examples/loop0-cases.json").read_text("utf-8-sig"))
        ]
        r = extract(p, dict(source="U1.32", destination="U4.8"))
        assert r["net"] == "SDA"
        assert r["via_count"] == 2
        assert abs(r["length_mm"] - 15.137) < 0.005
        assert 53.0 < r["coverage_pct"] < 55.0
        routes.append(r)
    for k in ["length_mm", "r_ohm", "c_f", "delay_s", "coverage_pct"]:
        assert abs(routes[0][k] / routes[1][k] - 1) < 0.002
