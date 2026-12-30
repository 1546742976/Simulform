"""Numerical plots, export reproducibility and negative controls."""

from __future__ import annotations

import csv
import json
from xml.etree import ElementTree

import numpy as np
import pytest

from simulform.board import DesignError
from simulform.signals.capture import Capture
from simulform.signals.charts import Chart, impedance, modes
from simulform.signals.lab import recipe, run_lab
from simulform.signals.report import engineering
from simulform.signals.rf_view import network_capture
from simulform.signals.sweep import Case, parameters, run_cases
from simulform.signals.sweep_results import common_traces, overlay
from simulform.signals.touchstone import Network, attach_network, read_network, write_network


@pytest.mark.parametrize(
    "key,view",
    [
        ("pcie", "eye"),
        ("usb", "response"),
        ("touchstone", "smith"),
        ("patch", "polar"),
        ("array", "impedance"),
        ("dipole", "port"),
    ],
)
def test_readout_and_report(key, view, tmp_path):
    c = run_lab(recipe(key))
    assert view in modes(c)
    chart = Chart(c, view)
    xml = chart.render(810, 389, True)
    assert ElementTree.fromstring(xml).tag.endswith("svg")
    point = chart.sample
    x, y = chart.point_sets[0]
    selected = chart.select(x[point], y[point])
    assert selected == point or abs(x[point] - x[selected]) + abs(y[point] - y[selected]) < 1e-4
    entry = c.export(tmp_path)
    report = entry.read_text("utf8")
    for mode in modes(c):
        assert (tmp_path / (mode + ".svg")).read_text("utf8") in report
    if view == "eye":
        e = c.info["eye"]
        assert 0.6 < e["height_v"] < 0.8 and 0.8 < e["width_ui"] < 1.0
        with (tmp_path / "eye.csv").open("r", encoding="utf-8-sig") as f:
            data = list(csv.reader(f))
        assert len(data) == len(chart.axis) + 1 and len(data[0]) == e["count"] + 2
        assert float(data[point + 1][2]) == pytest.approx(chart.volts[0, point])
        assert b"data:image/png;base64" in (tmp_path / "eye.svg").read_bytes()
        assert "channel.csv" in report
    elif view == "smith":
        assert chart.read(point)["端口阻抗"] == "10 + j20 Ω"
        assert (tmp_path / "rf.csv").exists()
    elif c.axis == "angle":
        net = read_network(attach_network(tmp_path / "network.s1p"))
        port = c.info["port"]
        assert np.allclose(net.s[:, 0, 0], np.asarray(port["s11_re"]) + 1j * np.asarray(port["s11_im"]))
        assert np.allclose(net.frequency, port["frequency_hz"])
        assert json.loads((tmp_path / "capture.json").read_text("utf8"))["axis"] == "angle"


def test_eye_closed_and_impedance_limits():
    assert impedance(0.0, 50) == 50
    assert impedance(-1.0, 50) == 0
    assert impedance(1.0, 50) is None
    v = recipe("eye")
    v["config"]["params"]["threshold"] = 2
    c = run_lab(v)
    assert not c.info["checks"]["eye"]
    assert c.info["eye"]["height_v"] == 0 and c.info["eye"]["top_v"] is None
    chart = Chart(c, "eye")
    assert chart.read(chart.sample)["高电平下界"] == engineering(c.info["measurements"]["min_high_v"], "V")
    assert "nan" not in chart.render().split("base64")[0].lower()


def test_touchstone_open_and_save_one_point(tmp_path):
    source = tmp_path / "夹具.S2P"
    write_network(source, Network([1e9], np.array([[[0, 1], [1, 0]]])))
    original = source.read_bytes()
    item = recipe(source)
    assert item["type"] == "touchstone"
    c = run_lab(item)
    assert len(c.x) == 1 and c.info["checks"]["passive"]
    assert Chart(c, "smith").read(0)["回波损耗"] == "∞ dB"
    c.export(tmp_path / "导出")
    assert source.read_bytes() == original
    b = run_lab(recipe(tmp_path / "导出/network.s2p"))
    assert abs(b.values["S11"][0]) < 1e-15
    other = recipe("pair")
    other["network"] = item["network"]
    with pytest.raises(DesignError, match="Touchstone"):
        run_lab(other)


def test_project_file_and_csv_links(tmp_path):
    c = run_lab(recipe("touchstone"))
    c.info["title"] = "<Demo> & 补充"
    c.export(tmp_path)
    report = (tmp_path / "signals.html").read_text("utf8")
    assert "<Demo>" not in report and "&lt;Demo&gt; &amp;" in report
    for item in ("network.s2p", "smith.svg", "rf.csv"):
        assert item in report and (tmp_path / item).is_file()


def test_eye_interpolates_the_actual_decision_instant(tmp_path):
    data = recipe("eye")
    data["config"]["params"]["phase"] = 41.3
    c = run_lab(data)
    chart = Chart(c, "eye")
    i = chart.sample
    assert chart.axis[i] == pytest.approx(0.413)
    assert np.all(np.diff(chart.axis) > 0)
    opening = c.info["measurements"]
    at = chart.volts[:, i]
    assert min(at[at > 0]) == pytest.approx(opening["min_high_v"])
    assert max(at[at < 0]) == pytest.approx(opening["max_low_v"])
    c.export(tmp_path)
    with (tmp_path / "eye.csv").open("r", encoding="utf-8-sig") as f:
        rows = list(csv.reader(f))
    assert float(rows[i + 1][0]) == chart.axis[i]


def test_smith_moves_group_delay_with_marker():
    c = run_lab(recipe("touchstone"))
    chart = Chart(c, "smith")
    point = chart.read(chart.sample)
    assert "min_hz" in c.stats()["S11"] and "minus_3db_hz" not in c.stats()["S11"]
    assert point["S21 插损"] == "3.0103 dB"
    assert "ps" in point["S21 群延时"]
    assert point["S21 群延时"] != chart.read(1)["S21 群延时"]


@pytest.mark.parametrize(("key", "channel"), [("rfline", "S21"), ("touchstone", "S21"), ("rfmatch", "S11")])
def test_phase_cursors_and_sweeps_use_the_same_continuous_values(key, channel, tmp_path):
    c = run_lab(recipe(key))
    signal = c.values[channel].copy()
    wrapped = np.angle(signal, deg=True)
    crossings = np.flatnonzero(abs(np.diff(wrapped)) > 180)
    assert len(crossings)
    trace = channel + " 相位"
    phase, unit = c.channels()[trace]
    assert unit == "°" and np.all(abs(np.diff(phase)) <= 180)
    curves = overlay([Case(1, 0, "base", {}, c)], trace).lines
    np.testing.assert_array_equal(next(iter(curves.values()))[0], phase)
    if key == "rfline":
        mid = np.mean(np.log10(c.x[139:141]))
        assert np.interp(mid, np.log10(c.x), phase) == pytest.approx(-179.5038, abs=1e-3)
    np.testing.assert_array_equal(c.values[channel], signal)
    page = c.export(tmp_path).read_text("utf-8")
    assert "相位已连续展开" in page
    with (tmp_path / "waveforms.csv").open(encoding="utf-8-sig", newline="") as f:
        degrees = np.array([float(row[channel + " deg"]) for row in csv.DictReader(f)])
    np.testing.assert_array_equal(degrees, wrapped)


def test_phase_at_a_branch_cut_and_known_sparse_line_delay():
    wave = np.exp(1j * np.deg2rad([170.0, -170.0]))
    ac = Capture("frequency", np.array([1, 100]), {"V(OUT)": wave}, {"V(OUT)": "V"})
    assert np.interp(1, np.log10(ac.x), ac.channels()["V(OUT) 相位"][0]) == pytest.approx(180)
    data = recipe("rfline")
    data["config"]["params"].update(
        kind="ideal", loss="none", disp="off", length_mm=300, er=4, start=1e8, stop=6e9, count=11
    )
    c = run_lab(data)
    for key in ("S12", "S21"):
        phase = c.channels()[key + " 相位"][0]
        delay = -np.diff(phase) / (360 * np.diff(c.x))
        np.testing.assert_allclose(delay, c.info["measurements"]["group_delay_s"], atol=1e-18)


def test_smith_and_readings_agree_on_conversion_loss_and_impedance_limits(tmp_path):
    data = recipe("touchstone")
    data["config"]["params"]["mode"] = "mixed"
    c = run_lab(data)
    chart = Chart(c, "smith")
    values = chart.read(chart.sample)
    assert values["驻波比"] == c.info["readings"]["驻波比"] == "∞"
    assert values["SCD11 模式转换衰减"] == c.info["readings"]["SCD11 · 模式转换衰减"]
    report = c.export(tmp_path).read_text("utf8")
    assert "SCD11 模式转换衰减" in report and "SCD11 插损" not in report
    for gamma in (0, 1e-15, 1 - 1e-13, 1 - 1e-15, 1 + 1e-15, 1 + 1e-4):
        cap = network_capture(Network([1e9], [[[gamma]]]), engine="test")
        shown = Chart(cap, "smith").read(0)
        text = cap.info["readings"]
        assert shown["驻波比"] == text["驻波比"]
        assert shown["回波损耗"] == text["S11 · 回波损耗"]
        assert ("开路" in shown["端口阻抗"]) == ("开路" in text["输入阻抗"])


@pytest.mark.parametrize(("target", "sample"), [(20, 20), (20.37, 20), (-30, 330), (30, 30)])
def test_array_markers_show_sampled_cut_peak_and_requested_steering(target, sample):
    data = recipe("array")
    data["config"]["params"]["scan"] = target
    c = run_lab(data)
    chart = Chart(c, "polar")
    values = chart.read(chart.sample)
    assert chart.axis[chart.sample] == sample
    assert c.info["measurements"]["cut_peak_deg"] == sample
    assert values["目标扫描角"] == engineering(target, "°")
    assert values["切面采样峰值"].startswith("H ")
    assert values["H"] == engineering(max(c.values["H"]), "dBi")
    assert c.info["measurements"]["cut_peak_dbi"] == pytest.approx(max(c.values["H"]))
    if sample != target and target > 0:
        assert c.info["measurements"]["cut_peak_dbi"] < c.info["measurements"]["gain_dbi"]


def test_polar_pointer_follows_the_outer_cut_when_e_is_null():
    data = recipe("array")
    data["config"]["params"]["scan"] = 30
    chart = Chart(run_lab(data), "polar")
    document = ElementTree.fromstring(chart.render(956, 420, True))
    i = chart.sample
    e, h = chart.point_sets
    assert (e[0][i], e[1][i]) == pytest.approx((chart.cx, chart.cy))
    expected = h[0][i], h[1][i]
    assert chart.polar_pointer(i) == pytest.approx(expected)
    lines = [line for line in document.findall("{*}line") if "stroke-dasharray" in line.attrib]
    assert len(lines) == 1
    end = float(lines[0].get("x2")), float(lines[0].get("y2"))
    assert end == pytest.approx(expected, abs=0.001)
    assert chart.select(*end) == i


def test_desktop_polar_pointer_and_phase_cursor(monkeypatch):
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtWidgets import QApplication

    from simulform.ui.chartview import ChartView
    from simulform.ui.scope import Scope

    app = QApplication.instance() or QApplication([])
    view = ChartView()
    scope = Scope()
    try:
        data = recipe("array")
        data["config"]["params"]["scan"] = 30
        view.resize(856, 350)
        view.show_chart(run_lab(data), "polar")
        chart = view.chart
        pointer = chart.polar_pointer
        seen = []

        def cursor(i):
            seen.append((i, pointer(i)))
            return seen[-1][1]

        monkeypatch.setattr(chart, "polar_pointer", cursor)
        view.show()
        app.processEvents()
        for index in (chart.sample, 150):
            view.select(index)
            assert not view.grab().isNull()
            assert seen[-1][0] == index
            assert seen[-1][1] == pytest.approx(tuple(v[index] for v in chart.point_sets[1]))

        base = recipe("rfline")
        c = run_lab(base)
        midpoint = float(np.mean(np.log10(c.x[139:141])))
        scope.set_capture(c)
        scope.set_selected(["S21 相位"])
        scope.cursors = [midpoint, np.log10(c.x[140])]
        row = scope.readings()[0][1:]
        assert row[0] == "-179.504 °"
        cases = run_cases(parameters(base)["length_mm"].vary(base, "30,60,90"))
        scope.set_capture(overlay(cases, "S21 相位"))
        scope.cursors = [midpoint, np.log10(c.x[140])]
        assert scope.readings()[1][1:] == row
    finally:
        for widget in (view, scope):
            widget.close()
            widget.deleteLater()


def test_array_sweep_and_port_markers_distinguish_operating_frequency(tmp_path):
    data = recipe("array")
    cases = run_cases(parameters(data)["scan"].vary(data, "10,20,30"))
    assert common_traces(cases)[0] == "H"
    c = cases[1].capture
    for mode in ("port", "impedance"):
        chart = Chart(c, mode)
        at = chart.read(chart.sample)
        assert at["频率"] == at["最低 S11 频点"] == "961 MHz"
        assert at["方向图观察频率"] == "1 GHz"
        assert chart.read(0)["最低 S11 频点"] == at["最低 S11 频点"]
    text = c.export(tmp_path).read_text("utf8")
    for phrase in ("方向图观察频率", "最低 S11 频点", "切面采样峰值", "目标扫描角"):
        assert phrase in text
