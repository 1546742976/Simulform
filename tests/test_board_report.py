"""Check the exported map against the solver, including ports and inline labels."""

import base64
import csv
import json
import zlib

import numpy as np
import pytest

from simulform.batch import solve_cases
from simulform.project import Project
from simulform.results import export_reports


def unpack(document):
    model = document.partition('<script type="application/json" id="model">')[2].partition("</script>")[0]
    data = json.loads(model)

    def values(n):
        block = data["blocks"][n]
        return np.frombuffer(zlib.decompress(base64.b64decode(block)), dtype="<f4")

    return data["scenes"], values


def test_board_report_roundtrip_geometry_heat_and_nodes(tmp_path):
    p = Project.create()
    p.cases[1].name = '示例 </script><i> " &'
    runs = []
    assert not solve_cases(p, [1, 2], lambda i, v: runs.append(v))
    report = export_reports(tmp_path, runs, p.board).read_text("utf8")
    assert "<i>" not in report and "&lt;/script&gt;" in report
    assert "http:" not in report and "https:" not in report
    model = report.split('<script type="application/json" id="model">')[1].split("</script>")[0]
    overlay = json.loads(model)["layout"]
    assert len(overlay["pads"]) == len(p.board.pads)
    assert len(overlay["traces"]) == len(p.board.traces)
    assert len(overlay["vias"]) == len(p.board.vias)
    assert overlay["traces"][0][0] == p.board.traces[0].layer + 1
    scenes, values = unpack(report)
    assert scenes[0]["name"] == p.cases[1].name
    assert [layer["mesh"] for layer in scenes[0]["layers"]] == [
        layer["mesh"] for layer in scenes[1]["layers"]
    ]
    for run, s in zip(runs, scenes, strict=True):
        f = run.fields
        assert s["row"]["amps"] == pytest.approx(run.meta["source_a"])
        assert s["outlines"] and s["heat"]
        assert np.allclose(
            values(s["heat"]["block"]).reshape(s["heat"]["shape"]),
            f["temp"] - s["heat"]["ambient"],
            equal_nan=True,
        )
        assert len(s["outlines"]) == 1 + len(p.board.holes) == 5
        assert next(pin for pin in s["pins"] if pin["pin"] == "J2.1")["layer"] == 1
        for layer in s["layers"]:
            rows = f["layers"] == (layer["number"] - 1)
            mesh = values(layer["mesh"]).reshape(-1, 7)
            assert np.allclose(mesh[:, :6].reshape(-1, 3, 2) + s["bounds"][:2], f["xy"][rows], atol=1e-5)
            assert np.all(mesh[:, 6] == f["net"][rows])
            data = values(layer["values"]).reshape(-1, 5)
            assert np.allclose(data[:, :3], f["drop"][rows])
            assert np.allclose(data[:, 3], f["density"][rows])
            assert np.allclose(data[:, 4], f["loss"][rows])
    with (tmp_path / "case-01" / "load-steps.csv").open(encoding="utf-8-sig", newline="") as f:
        row = list(csv.DictReader(f))[1]
        drop = float(row["shared_drop_v"]) + (float(row["feed_ohm"]) + float(row["return_ohm"])) * float(
            row["amps"]
        )
        assert drop == pytest.approx(runs[0].meta["loads"][1]["drop_v"])


def test_limited_preview_does_not_drop_numerical_results(tmp_path, monkeypatch):
    monkeypatch.setattr("simulform.board_report.MAX_ENCODED", 1)
    p = Project.create()
    p.case.settings.thermal = False
    runs = []
    assert not solve_cases(p, [1], lambda i, v: runs.append(v))
    scene = unpack(export_reports(tmp_path, runs).read_text("utf8"))[0][0]
    assert scene["heat"] is None
    assert all(layer["values"] is None for layer in scene["layers"])
    assert (tmp_path / "case-01/fields.npz").stat().st_size > 100


def test_fractional_ambient_has_no_false_heat_at_zero_load(tmp_path):
    project = Project.create()
    project.cases[0].settings.temperature_c = 20.1
    runs = []
    assert not solve_cases(project, [0], lambda i, v: runs.append(v))
    scenes, values = unpack(export_reports(tmp_path, runs).read_text("utf8"))
    heat = scenes[0]["heat"]
    assert heat["ambient"] == 20.1
    assert np.nanmax(np.abs(values(heat["block"]))) == 0
    assert scenes[0]["limits"]["rise"] == [0, 0, 0]


def test_probe_export_and_heat_solver_agree_on_exact_cell_boundaries(tmp_path):
    from simulform.dc import simulate
    from simulform.results import Run
    from simulform.scenario import Heat

    p = Project.create()
    p.index = 1
    p.case.settings.thermal_mm = 0.8
    p.case.heat = [Heat("R2", 0.5)]
    p.case.probes.append("R2.2")
    result = simulate(p.board, p.case)
    run = Run.from_result(p, p.index, result)
    pad = p.board.pad("R2.2")
    assert pad.pos == (20, 12)
    expect = result.heat.at(*pad.pos)
    assert run.temperature(*pad.pos) == expect
    export_reports(tmp_path, [run])
    with (tmp_path / "case-01/probes.csv").open(encoding="utf-8-sig", newline="") as fp:
        row = next(r for r in csv.DictReader(fp) if r["pin"] == "R2.2")
    assert float(row["temperature_c"]) == expect
