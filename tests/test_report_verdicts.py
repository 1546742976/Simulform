"""Check the same verdicts in the saved measurements, desktop rows and offline HTML."""

from __future__ import annotations

import json
from html.parser import HTMLParser

import numpy as np
import pytest

from simulform.board import DesignError
from simulform.signals.capture import Capture
from simulform.signals.lab import recipe, run_lab
from simulform.signals.ngspice import find_engine
from simulform.signals.report import failed_checks, render


class Failures(HTMLParser):
    def __init__(self, page):
        super().__init__()
        self.items = []
        self.listing = False
        self.feed(page)
        self.close()

    def handle_starttag(self, tag, attrs):
        if tag == "section" and dict(attrs).get("class") == "failed":
            self.listing = True
        if tag == "li" and self.listing:
            self.items.append("")

    def handle_data(self, data):
        if self.listing and self.items:
            self.items[-1] += data.strip()

    def handle_endtag(self, tag):
        if tag == "section":
            self.listing = False


@pytest.mark.parametrize("limit, failures", [(0.01, ["next", "fext"]), (0.1, ["fext"]), (0.2, [])])
def test_crosstalk_lists_all_excess_peaks(tmp_path, limit, failures):
    data = recipe("xtalk")
    data["config"]["params"]["limit"] = limit
    c = run_lab(data)
    page = c.export(tmp_path).read_text("utf-8")
    info = json.loads((tmp_path / "capture.json").read_text("utf-8"))["info"]
    labels = {"next": "近端串扰 NEXT", "fext": "远端串扰 FEXT"}
    assert Failures(page).items == [labels[key] for key in failures]
    for key, label in labels.items():
        over = key in failures
        assert (max(abs(c.values[f"V({key.upper()})"])) > limit) == over
        assert info["checks"][key] is not over
        assert ("未通过" in info["readings"][label]) == over
        assert c.info["readings"][label] in page


def test_i2c_reports_message_success_and_three_independent_failed_checks(tmp_path):
    try:
        find_engine()
    except DesignError:
        pytest.skip("needs ngspice")
    c = run_lab(recipe("i2c"))
    page = c.export(tmp_path).read_text("utf-8")
    assert c.info["checks"] == dict(data=True, rise=False, timing=False, sink=True, electrical=False)
    assert Failures(page).items == ["30% → 70% 上升", "时钟与数据建立", "电气与时序"]
    reads = c.info["readings"]
    assert reads["报文与应答"] == "通过"
    assert "未通过" in reads["时钟与数据建立"] and "SCL 高" in reads["时钟与数据建立"]
    assert "600 ns" in reads["时钟与数据建立"] and reads["时钟与数据建立"] in page
    assert c.info["measurements"]["high_s"] < 600e-9


def test_unchecked_conditions_and_escaped_failure_labels():
    c = Capture("point", np.array([0]), {"V(X)": [1]}, {"V(X)": "V"})
    for checks in (None, {}, {"not_tested": None}, {"next": True}):
        c.info = {} if checks is None else {"checks": checks}
        page = render(c)
        assert '<section class="failed">' not in page and "全通过" not in page and "全部通过" not in page
    c.info["checks"] = {"return_SDA": False, "<unknown>": False, "other": None}
    page = render(c)
    assert "&lt;unknown&gt;" in page and "<unknown>" not in page
    assert Failures(page).items == ["SDA · 参考地覆盖", "<unknown>"]


def test_same_key_distinguishes_adc_and_transmission_line_settling():
    assert failed_checks({"model": "adc", "checks": {"settled": False}}) == ["建立误差 ≤ ½ LSB"]
    assert failed_checks({"model": "xtalk", "checks": {"settled": False}}) == ["翻转前残差"]
