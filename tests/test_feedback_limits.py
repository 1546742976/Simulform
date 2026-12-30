"""Firmware sweep verdicts must survive unit conversion, export and reopening."""

import csv
import json

import pytest

from simulform.firmware.images import TARGETS
from simulform.signals.lab import recipe, run_lab
from simulform.signals.sweep import parameters, run_cases
from simulform.signals.sweep_results import comparison_table, export_sweep


@pytest.mark.parametrize("model", list(TARGETS))
def test_exact_rc_sync_limit_survives_unit_conversion(model):
    data = recipe(model)
    values = data["config"]["params"]
    values["dt"] = "10us"
    for c in (1e-7, "0.1uF", "100nF", "100000pF"):
        values["c"] = c
        cap = run_lab(data)
        assert cap.info["checks"]["sampling"]
        m = cap.info["measurements"]
        assert m["step_s"] == m["max_step_s"]
    # The tolerance only covers floating-point noise, not a physical change.
    values["c"] = "99.999999999nF"
    assert not run_lab(data).info["checks"]["sampling"]
    values.update(c="100nF", dt="10001ns")
    assert not run_lab(data).info["checks"]["sampling"]


def test_pair_sweep_verdicts_and_directional_csv_survive_reopening(tmp_path):
    data = recipe("pair")
    step = parameters(data)["dt"]
    # A→B has a 10 µs limit, B→A 9 µs. Non-integer steps must fail in
    # isolation. Both receivers still respond when the step is too large.
    cases = run_cases(step.vary(data, "9us,9000.5ns,10us,10001ns"))
    expected = ["检查通过", "计算失败", "有未通过项", "有未通过项"]
    _, table = comparison_table(cases)
    assert table[0][1:] == expected
    ui = {row[0]: row[1:] for row in table}
    page = export_sweep(tmp_path, step, cases).read_text("utf-8")
    index = json.loads((tmp_path / "sweep.json").read_text("utf-8"))
    with (tmp_path / "sweep.csv").open(encoding="utf-8-sig", newline="") as f:
        rows = list(csv.DictReader(f))
    assert [row["status"] for row in rows] == expected
    assert [row["status"] for row in index["cases"]] == expected
    for link, label, limit in [("ab", "A → B", 10000), ("ba", "B → A", 9000)]:
        header = label + " · 同步采样"
        assert header in page
        prefix = f"measure.{link}."
        assert not rows[1][prefix + "charge_s"] and not rows[1]["check.sampling_" + link]
        for k, step_ns in ((0, 9000), (2, 10000), (3, 10001)):
            passed = step_ns <= limit
            assert ui[header][k].startswith("通过" if passed else "未通过")
            assert ui[label + " · 接收响应"][k] == "通过"
            assert rows[k]["check.sampling_" + link] == str(passed)
            assert float(rows[k][prefix + "max_step_s"]) == limit * 1e-9
            assert float(rows[k][prefix + "step_s"]) == step_ns * 1e-9
            c = run_lab(recipe(tmp_path / index["cases"][k]["recipe"]))
            assert c.info["checks"]["sampling_" + link] is passed
            for key in ("charge_s", "input_s", "receiver_ack_s", "response_s"):
                assert float(rows[k][prefix + key]) == c.info["measurements"][link][key]
