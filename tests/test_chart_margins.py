"""Check the same SVG text bounds used by the desktop plot and exported report."""

import re
from itertools import count, pairwise
from xml.etree import ElementTree

import numpy as np
import pytest
from PySide6.QtSvg import QSvgRenderer

from simulform.signals.capture import Capture
from simulform.signals.charts import Chart
from simulform.signals.lab import recipe, run_lab


def check_labels(svg, width):
    ids = count()
    marked = re.sub(r"<text ", lambda _: f'<text id="label{next(ids)}" ', svg)
    renderer = QSvgRenderer(marked.encode("utf8"))
    assert renderer.isValid()
    assert renderer.viewBox().width() == width
    frequencies = []
    for i, label in enumerate(ElementTree.fromstring(svg).findall("{*}text")):
        box = renderer.boundsOnElement(f"label{i}")
        assert not box.isEmpty()
        assert 3 <= box.left() < box.right() <= width - 3, (label.text, box)
        if label.text.endswith("Hz") and label.get("text-anchor") == "middle":
            frequencies.append(box)
    for left, right in pairwise(frequencies):
        assert left.right() + 3 <= right.left()


def test_tdr_report_preserves_signed_ticks_and_probe_on_resize(app, tmp_path):
    capture = run_lab(recipe("tdr"))
    capture.export(tmp_path)
    svg = (tmp_path / "response.svg").read_text("utf8")
    assert "-0.0007714 dB" in svg
    check_labels(svg, 956)
    chart = Chart(capture, "response")
    for width in (260, 360, 810):
        check_labels(chart.render(width, 160), width)
        x, y = chart.point_sets[0]
        assert chart.select(x[chart.sample], y[chart.sample]) == chart.sample


@pytest.mark.parametrize("width", [260, 325, 956])
def test_frequency_endpoints_and_small_db_range_stay_inside_port_plot(app, width):
    hz = np.linspace(1.234e-18, 9.876e120, 5)
    gamma = np.linspace(1 - 1e-8, 1 + 1e-8, len(hz))
    port = dict(frequency_hz=hz, z0_ohm=50, s11_re=gamma, s11_im=np.zeros_like(hz))
    capture = Capture("frequency", hz, {"S11": gamma}, {"S11": ""}, {"port": port})
    check_labels(Chart(capture, "port").render(width, 420), width)


def test_eye_voltage_labels_fit_across_si_prefix_limits(app):
    chart = Chart(run_lab(recipe("eye")), "eye")
    for scale in (1e-18, 1e95):
        chart.bounds = (-1.234 * scale, 1.234 * scale)
        check_labels(chart.render(260, 160), 260)
