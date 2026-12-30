"""Contracts shared by signal reports and multi-case reports, without a browser dependency."""

from html.parser import HTMLParser

import numpy as np
import pytest

from simulform.signals.capture import Capture
from simulform.signals.lab import recipe, run_lab
from simulform.signals.report import render
from simulform.signals.sweep import parameters
from simulform.signals.sweep_results import export_sweep


class Report(HTMLParser):
    def __init__(self, html):
        super().__init__()
        self.links = []
        self.ids = set()
        self.regions = []
        self.divs = []
        self.plots = self.tables = 0
        self.column_count = 0
        self.print_labels = []
        self.viewports = []
        self.feed(html)
        self.close()
        assert len(self.viewports) == 1 and "width=device-width" in self.viewports[0]
        assert len(self.regions) == self.plots + self.tables
        assert not self.divs
        assert "@media print" in html and "attr(data-label)" in html
        for region in self.regions:
            assert region["tabindex"] == "0" and region["aria-label"]
            assert region["aria-describedby"] in self.ids

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        assert tag not in ("script", "iframe")
        if "id" in attrs:
            self.ids.add(attrs["id"])
        if tag == "meta" and attrs.get("name") == "viewport":
            self.viewports.append(attrs["content"])
        if tag == "a":
            self.links.append(attrs["href"])
        if tag == "div":
            self.divs.append(attrs.get("role"))
            if attrs.get("role") == "region":
                self.regions.append(attrs)
        if tag == "svg":
            assert self.divs[-2:] == ["region", "img"]
            self.plots += 1
        if tag == "table":
            assert self.divs[-1] == "region"
            self.tables += 1
        if tag == "th":
            assert attrs["scope"] in ("col", "row")
            if attrs["scope"] == "col":
                self.column_count += 1
        if tag == "td" and "data-label" in attrs:
            self.print_labels.append(attrs["data-label"])

    def handle_endtag(self, tag):
        if tag == "div":
            self.divs.pop()


def test_long_probe_and_extreme_readings_survive_screen_and_print():
    name = 'V(<script>"' + "RESULT_" * 30 + "&)"
    y = np.array([-3.0e54, 2.0e54, 4.0e54, -8.0e54])
    capture = Capture("time", np.arange(4) * 1.0e-4, {name: y}, {name: "V"})
    capture.info.update(title=name, readings={name: name}, warnings=[name])
    page = render(capture)
    report = Report(page)
    assert report.plots == 1 and report.tables == 2
    assert name not in page and "&lt;script&gt;&quot;" in page
    assert "-8e+54" in page and "4e+54" in page and "—" in page
    assert len(report.print_labels) == report.column_count - 1
    assert {"单位", "最大", "上升时间 s", "有效值"} <= set(report.print_labels)
    np.testing.assert_array_equal(capture.values[name], y)


@pytest.mark.parametrize("key", ["pcie", "touchstone", "patch"])
def test_special_plots_keep_standalone_svg_and_local_links(tmp_path, key):
    page = run_lab(recipe(key)).export(tmp_path).read_text("utf8")
    report = Report(page)
    files = list(tmp_path.glob("*.svg"))
    assert files and report.plots > len(files)
    assert all((tmp_path / link).is_file() for link in report.links)
    for path in files:
        assert path.read_text("utf8") in page
        assert path.name in report.links


def test_sweep_print_repeats_case_labels_including_failed_case(tmp_path):
    data = recipe("step")
    parameter = parameters(data)["R1"]
    cases = parameter.vary(data, "1,2,3,4,5,6,7,8")
    for case in cases[:-1]:
        case.capture = Capture("time", np.arange(3), {"V(A)": [0, case.index, 0]}, {"V(A)": "V"})
    cases[-1].label = "<open>" * 25
    cases[-1].error = "检查 <source>"
    page = export_sweep(tmp_path, parameter, cases).read_text("utf8")
    report = Report(page)
    assert report.plots == report.tables == 1
    assert report.column_count == len(cases) + 1
    assert report.print_labels[:8] == [f"{case.index} · {case.label}" for case in cases]
    assert "case-08/signals.html" not in report.links and "计算失败" in page
    assert "检查 &lt;source&gt;" in page and "检查 <source>" not in page
    assert all((tmp_path / link).is_file() for link in report.links)
