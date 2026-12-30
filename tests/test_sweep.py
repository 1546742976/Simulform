"""Single-variable sweeps retain input, native samples, partial failures and honest units."""

import csv
import json
from copy import deepcopy

import numpy as np
import pytest

from simulform.__main__ import main
from simulform.board import DesignError
from simulform.signals.capture import Capture
from simulform.signals.lab import TITLES, recipe
from simulform.signals.ngspice import find_engine
from simulform.signals.sweep import PREFERRED, Case, parameters, run_cases
from simulform.signals.sweep_results import common_traces, comparison_table, export_sweep, overlay


def test_all_examples_supply_a_valid_parameter():
    for name in TITLES:
        data = recipe(name)
        before = deepcopy(data)
        options = parameters(data)
        key = PREFERRED.get(name, "C1" if "C1" in options else next(iter(options)))
        parameter = options[key]
        cases = parameter.vary(data, parameter.suggestion())
        assert 2 <= len(cases) <= 8
        assert data == before and any(c.value == pytest.approx(parameter.value) for c in cases)
        assert len({c.data["config"]["name"] for c in cases}) == len(cases)


@pytest.mark.parametrize(
    "input_", ["", "0", "1k,1kΩ", "30,1uF", "1k,1000", "-1,2", "1,2,3,4,5,6,7,8,9", "nan,3"]
)
def test_invalid_values(input_):
    data = recipe("step")
    with pytest.raises(DesignError):
        parameters(data)["R1"].vary(data, input_)


def test_filter_only_numeric_fields_and_modelled_inputs():
    d = recipe("patch")
    assert set(parameters(d)).isdisjoint({"pad", "mesh", "layers", "boundary", "hz"})
    d["config"]["params"].update(solver="openems", geometry="board", observe="fixed")
    options = parameters(d)
    assert (
        {"mesh", "layers", "hz"} <= options.keys() and "length" not in options and "height" not in options
    )
    data = recipe("pcie")
    assert "resolution" not in parameters(data) and "length_mm" in parameters(data)
    data["routes"] = {"P": {}, "N": {}}
    assert "length_mm" not in parameters(data) and "resolution" in parameters(data)
    mixed = recipe("examples/rf/mixed.ts")
    assert "fc" not in parameters(mixed)
    assert "length" not in parameters(recipe("dipole"))


def test_partial_and_output_keeps_original_traces(tmp_path):
    data = recipe("pcie")
    edge = parameters(data)["edge"]
    items = edge.vary(data, "15p, 1p, 55ps")
    notes = []
    run_cases(items, progress=lambda i, s: notes.append(i))
    assert notes == [1, 2, 3] and items[1].error
    assert items[0].capture and items[2].capture
    assert common_traces(items)[0] == "V(RX)"
    g = overlay(items, "V(RX)")
    assert len(g.lines) == 2 and list(g.lines)[1].startswith("3 ·")
    assert comparison_table(items)[1][1][0] == "诊断"
    dest = tmp_path / "扫描"
    report = export_sweep(dest, edge, items)
    assert report.is_file() and "case-01/signals.html" in report.read_text("utf8")
    assert (dest / "case-02/experiment.json").is_file() and not (dest / "case-02/signals.html").exists()
    assert json.loads((dest / "sweep.json").read_text("utf8"))["cases"][1]["error"]
    with (dest / "sweep.csv").open("r", encoding="utf-8-sig") as f:
        rows = list(csv.DictReader(f))
    assert len(rows) == 3 and rows[0]["measure.sample_errors"] == "0" and rows[1]["status"] == "计算失败"
    with pytest.raises(DesignError, match="已有文件"):
        export_sweep(dest, edge, items)


def test_common_support_no_extrapolation_or_phase_wrap():
    def test_case(i, x, y):
        cap = Capture("frequency", np.array(x), {"S11": np.exp(1j * np.deg2rad(y))}, {"S11": ""})
        return Case(i, i, str(i), {}, cap)

    a = test_case(1, [1, 100], [170, -170])
    b = test_case(2, [10, 100, 200], [170, 178, 179])
    g = overlay([a, b], "S11 相位")
    assert g.x.tolist() == [10, 100]
    assert np.allclose(next(iter(g.lines.values()))[0], [180, 190])
    assert len(a.capture.x) == 2 and a.capture.x[0] == 1
    c = test_case(3, [500], [170])
    with pytest.raises(DesignError, match="交集"):
        overlay([a, c], "S11 幅值")


def test_abort_and_real_cli(tmp_path, capsys):
    data = recipe("tdr")
    p = parameters(data)["length_mm"]
    with pytest.raises(DesignError, match="取消"):
        run_cases(p.vary(data, "20mm,30mm"), cancel=lambda: True)
    assert main(["--signal", "tdr", "--sweep", "list"]) == 0
    assert "length_mm" in capsys.readouterr().out
    assert main(["--signal", "tdr", "--sweep", "length_mm=70,140", "-o", str(tmp_path)]) == 0
    assert (tmp_path / "sweep.html").is_file()
    assert main(["--signal", "all", "--sweep", "list"]) == 2
    assert main(["--signal", "tdr", "--sweep", "bad=2,3"]) == 2


def test_native_circuit_passives_and_i2c_criteria():
    try:
        find_engine()
    except DesignError:
        pytest.skip("needs ngspice")
    for name in ("divider", "lowpass", "i2c"):
        data = recipe(name)
        if name == "i2c":
            items = parameters(data)["pullup"].vary(data, "1k, 2.2k, 4.7k")
            run_cases(items)
            assert [c.status for c in items] == ["有未通过项", "检查通过", "有未通过项"]
            assert all(c.capture.info["checks"]["data"] for c in items)
            assert not items[0].capture.info["checks"]["sink"]
            assert not items[2].capture.info["checks"]["rise"]
        elif name == "divider":
            items = parameters(data)["R1"].vary(data, "1k, 4k")
            run_cases(items)
            assert [c.capture.stats()["V(OUT)"]["value"] for c in items] == pytest.approx([2.5, 1.0])
        else:
            items = parameters(data)["C1"].vary(data, "500n,1u")
            run_cases(items)
            assert common_traces(items)[0] == "V(OUT) 幅值"
            assert [c.capture.stats()["V(OUT)"]["minus_3db_hz"] for c in items] == pytest.approx(
                [318.31, 159.15], rel=0.0003
            )


@pytest.mark.parametrize("kind", ["xtalk", "skew"])
def test_sweep_terminations_only_when_they_control_loading(kind):
    data = recipe(kind)
    assert {"rs", "rl"} <= parameters(data).keys()
    for mode in ("geometric", "odd"):
        data["config"]["params"]["termination"] = mode
        assert {"rs", "rl"}.isdisjoint(parameters(data))


def test_calibration_line_ignores_manually_entered_terminations(tmp_path):
    from simulform.signals.touchstone import attach_network

    data = recipe("pcie")
    data["network"] = attach_network("examples/rf/lowpass.s2p")
    assert {"rs", "rl"} <= parameters(data).keys()
    p = tmp_path / "matched.s2p"
    p.write_text("! R 50 is a placeholder. Do not renormalize.\n# Hz S RI R 50\n1 0 0 1 0 1 0 0 0")
    data["network"] = attach_network(p)
    assert {"rs", "rl"}.isdisjoint(parameters(data))


def test_port_sweep_displays_the_active_matrix_element_and_retains_fixed_traces():
    raw = recipe("examples/rf/pair.s4p")
    par = parameters(raw)["out_port"]
    cases = run_cases(par.vary(raw, "2,3,4"))
    names = common_traces(cases)
    assert names[0] == "当前传输 幅值" and "S21 幅值" in names
    graph = overlay(cases, names[0])
    for key, case, (y, unit) in zip(graph.lines, cases, graph.lines.values(), strict=True):
        name = case.capture.info["rf"]["transfer"]
        assert key.endswith(name) and unit == "dB"
        assert np.allclose(y, 20 * np.log10(np.maximum(np.abs(case.capture.values[name]), 1e-18)))
    assert not np.array_equal(*[item[0] for item in list(graph.lines.values())[:2]])
    assert common_traces(cases[1:2])[0] == "S31 幅值"
    assert "out_port" not in parameters(recipe("touchstone"))
    inputs = parameters(raw)["in_port"]
    items = run_cases(inputs.vary(raw, "1,2,3"))
    assert "当前反射 相位" in common_traces(items)
    assert all(k.endswith(f"S{i}{i}") for i, k in enumerate(overlay(items, "当前反射 相位").lines, 1))
