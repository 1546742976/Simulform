"""Eye probe, folded data and offline reports must agree with the sent bits."""

import csv
import os
from xml.etree import ElementTree

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
import numpy as np
import pytest
from PySide6.QtCore import Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from simulform.signals.charts import GOLD, Chart, density
from simulform.signals.lab import recipe, run_lab
from simulform.signals.report import engineering
from simulform.ui.chartview import ChartView
from simulform.ui.style import theme


def eye(**settings):
    data = recipe("eye")
    data["config"]["params"].update(settings)
    return run_lab(data)


@pytest.mark.parametrize("phase,errors", [(2, 6), (50, 0), (98, 1)])
def test_eye_probe_follows_transmitted_bits(phase, errors):
    c = eye(phase=phase)
    chart = Chart(c, "eye")
    m = c.info["measurements"]
    assert m["sample_errors"] == errors
    i = chart.sample
    j = int(np.searchsorted(chart.axis, 1 + phase * 0.01))
    assert np.array_equal(chart.volts[:, i], [e["input_v"] for e in c.events])
    assert np.array_equal(chart.volts[:, j], np.roll(chart.volts[:, i], -1))
    for index in (i, j):
        probe = chart.read(index)
        assert probe["采样错误 / 总位数"] == f"{errors} / 127"
        assert probe["低电平上界"] == engineering(m["max_low_v"], "V")
        assert probe["高电平下界"] == engineering(m["min_high_v"], "V")
    if phase == 2:
        assert m["max_low_v"] > 0 > m["min_high_v"]
    svg = ElementTree.fromstring(chart.render(marker=True))
    assert bool(svg.findall(f".//{{*}}line[@stroke='{GOLD}']")) == (errors == 0)
    assert ("眼图闭合" in "".join(svg.itertext())) == bool(errors)


@pytest.mark.parametrize("threshold,errors", [(-2, 63), (2, 64)])
def test_threshold_outside_signal_is_drawn_at_its_voltage(tmp_path, threshold, errors):
    c = eye(threshold=threshold)
    chart = Chart(c, "eye")
    lo, hi = chart.bounds
    assert lo < threshold < hi
    assert chart.read(chart.sample)["采样错误 / 总位数"] == f"{errors} / 127"
    # Standalone SVG and interactive probe marker must hit the actual threshold.
    xml = chart.render(956, 420, True)
    svg = ElementTree.fromstring(xml)
    y = 36 + (420 - 72) * (hi - threshold) / (hi - lo)
    line = svg.find(".//{*}line[@stroke='#af946d']")
    marker = svg.find(".//{*}circle[@stroke='#fff']")
    assert float(line.attrib["y1"]) == pytest.approx(y, abs=0.001)
    assert float(marker.attrib["cy"]) == pytest.approx(y, abs=0.001)
    assert np.allclose(chart.point_sets[0][1], y)
    report = c.export(tmp_path).read_text("utf8")
    assert (tmp_path / "eye.svg").read_text("utf8") == xml
    assert xml in report
    for key, value in chart.read(chart.sample).items():
        assert f"{key}  {value}" in report


@pytest.mark.parametrize("target", ["min_high_v", "max_low_v"])
def test_exact_threshold_tie_counts_in_both_intervals(target):
    threshold = eye().info["measurements"][target]
    c = eye(threshold=threshold)
    assert c.info["measurements"]["sample_errors"] == 1
    chart = Chart(c, "eye")
    for phase in (0.5, 1.5):
        i = int(np.searchsorted(chart.axis, phase))
        assert np.any(chart.volts[:, i] == threshold)
        assert chart.read(i)["采样错误 / 总位数"] == "1 / 127"


def test_csv_and_probe_keep_receiver_knots_and_requested_phase(tmp_path):
    c = eye(phase=41.3, noise=0.05)
    chart = Chart(c, "eye")
    c.export(tmp_path)
    with (tmp_path / "eye.csv").open(encoding="utf-8-sig") as f:
        rows = list(csv.reader(f))
    data = np.array(rows[1:], dtype=float)
    assert np.array_equal(data[:, 0], chart.axis)
    assert np.array_equal(data[:, 2:].T, chart.volts)
    assert np.all(np.diff(chart.axis) > 0)
    assert chart.axis[chart.sample] == pytest.approx(0.413)
    # Every original receiver knot in the first UI is a selectable point.
    e = c.info["eye"]
    t = (c.x - e["origin_s"]) / e["ui_s"]
    inside = (t >= 0) & (t < 1)
    indices = np.argmin(abs(t[inside, None] - chart.axis), axis=1)
    assert np.allclose(t[inside], chart.axis[indices])
    assert np.allclose(c.values["V(RX)"][inside], chart.volts[0, indices])
    # 1 and 2 UI are the starts of the next two symbols.
    for phase in (1, 2):
        at = int(np.searchsorted(chart.axis, phase))
        assert np.array_equal(chart.volts[:, at], np.roll(chart.volts[:, 0], -phase))
        assert chart.read(at)["采样错误 / 总位数"] == chart.read(0)["采样错误 / 总位数"]


def test_subpixel_peak_reaches_density_plot():
    # The pulse is wholly within one image column, including its two edges.
    phases = np.array([0.0, 0.11, 0.12, 0.13, 2.0])
    volts = np.array([[0.0, 0.0, 1.0, 0.0, 0.0]])
    pixels = density(volts, 0, 1, w=10, h=80, phases=phases)
    background = pixels[0, 1]
    assert np.all(np.any(pixels[:, 0] != background, axis=1))
    assert np.all(pixels[:40, 1:] == background)


def test_missing_expected_data_does_not_invent_an_opening():
    c = eye(phase=2)
    c.events.clear()
    chart = Chart(c, "eye")
    probe = chart.read(chart.sample)
    assert probe["采样错误 / 总位数"] == probe["低电平上界"] == probe["高电平下界"] == "—"


def test_qt_probe_across_both_ui_and_resize():
    app = QApplication.instance() or QApplication([])
    theme(app)
    c = eye(phase=2)
    view = ChartView()
    try:
        view.resize(795, 340)
        view.show_chart(c, "eye")
        view.show()
        app.processEvents()
        assert view.renderer.isValid() and not view.grab().isNull()
        initial = view.read()
        assert initial["采样错误 / 总位数"] == "6 / 127"
        chart = view.chart
        center = int(np.searchsorted(chart.axis, 1.5))
        view.select(center)
        assert view.read()["采样错误 / 总位数"] == "0 / 127"
        QTest.keyClick(view, Qt.Key_Left)
        assert view.current == center - 1
        QTest.keyClick(view, Qt.Key_End)
        assert view.read()["相位"] == "2 UI"
        view.resize(260, 152)
        app.processEvents()
        assert view.renderer.isValid() and not view.grab().isNull()
        assert view.renderer.defaultSize().width() == view.width()
        assert "眼图闭合" in chart.render(view.width(), view.height())
        QTest.mouseDClick(view, Qt.LeftButton)
        assert view.read() == initial
    finally:
        view.close()
        view.deleteLater()
