"""Small loads must survive desktop edits, worker snapshots and project round-trips."""

import csv
import json
import re
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest
from PySide6.QtCore import QLocale, QPointF, QProcess, Qt
from PySide6.QtGui import QImage, QPainter
from PySide6.QtTest import QTest

from simulform.batch import solve_cases
from simulform.demo import reference_board
from simulform.project import Project
from simulform.results import display_value, export_reports, summary_row
from simulform.scenario import Heat, Link
from simulform.ui.dialogs import Options
from simulform.ui.field import COLORMAP, field_image
from simulform.ui.main import Window


@pytest.fixture
def window(app, tmp_path):
    p = Project.create(reference_board())
    p.case.source.volts = 1.23456
    p.case.loads[0].amps = 0.00004
    p.case.settings.precise = False
    p.save(tmp_path / "微安负载.sform")
    w = Window(start_demo=False)
    w.install(Project.load(p.path))
    w.resize(990, 610)
    w.show()
    w.activateWindow()
    if w.editor.isHidden():
        w.bar.shortcuts["editor"].click()
    app.processEvents()
    yield w
    if w.job:
        w.stopped = True
        w.finish(-1)
    w.dirty = False
    w.close()


def test_thermal_toggle_keeps_microamps_in_worker_and_project(window, app):
    p, editor = window.project, window.editor
    assert editor.amps.value() == 0.00004
    assert editor.volt.value() == 1.23456
    for spin in (editor.amps, editor.volt):
        assert spin.locale().toDouble(spin.cleanText()) == (spin.value(), True)
        assert spin.fontMetrics().horizontalAdvance(spin.text()) <= spin.lineEdit().width()
    assert not editor.scroll.horizontalScrollBar().maximum()
    editor.thermal.click()
    assert p.case.settings.thermal
    assert p.case.source.volts == 1.23456
    assert p.case.loads[0].amps == 0.00004
    assert not solve_cases(p, [p.index], lambda i, r: window.runs.update({i: r}))
    window.refresh()
    app.processEvents()
    assert window.view.run.meta["loads"][0]["amps"] == 0.00004
    editor.method.setCurrentIndex(1)
    assert p.case.loads[0].distribution == "equal"
    assert not window.view.run
    editor.precision.setCurrentIndex(1)
    assert p.case.settings.precise
    window.save()
    restored = Project.load(p.path)
    assert restored.case.source.volts == 1.23456
    assert restored.case.loads[0].amps == 0.00004


def test_small_edits_reach_shortcuts_before_focus_changes(window, app, monkeypatch):
    requests = []

    def start(process, program, args):
        requests.append(json.loads((Path(args[-1]) / "job.json").read_text("utf8")))

    monkeypatch.setattr(QProcess, "start", start)
    p, editor = window.project, window.editor
    for spin, value, shortcut in (
        (editor.volt, "1.23456789", Qt.Key_S),
        (editor.amps, "0.000000125", Qt.Key_F5),
    ):
        spin.setLocale(QLocale.c())
        editor.scroll.ensureWidgetVisible(spin)
        spin.setFocus()
        app.processEvents()
        QTest.keyClick(spin, Qt.Key_A, Qt.ControlModifier)
        QTest.keyClicks(spin, value)
        assert spin.hasFocus()
        if shortcut == Qt.Key_S:
            QTest.keyClick(spin, shortcut, Qt.ControlModifier)
            assert Project.load(p.path).case.source.volts == 1.23456789
        else:
            QTest.keyClick(spin, shortcut)
    assert requests[0]["indices"] == [p.index]
    case = requests[0]["project"]["cases"][p.index]
    assert case["source"]["volts"] == 1.23456789
    assert case["loads"][0]["amps"] == 0.000000125


def test_case_and_load_changes_keep_full_precision(window, app):
    p = Project.create()
    p.case.loads[0].amps = 1.23456789123456e-14
    p.case.loads[1].amps = 0.12345678912345678
    p.case.source.volts = 3.3333333333333335
    original = p.data()
    window.install(p)
    editor = window.editor
    for idx in (1, 0):
        editor.loads.setCurrentIndex(idx)
        window.view.setFocus()
        app.processEvents()
        assert not editor.amps.grab().isNull()
        assert editor.amps.lineEdit().toolTip() == editor.amps.text()
        assert editor.amps.value() == p.case.loads[idx].amps
    editor.cases.setCurrentIndex(0)
    editor.cases.setCurrentIndex(original["selected"])
    assert p.data() == original
    assert not window.dirty
    editor.volt.setValue(2.000001)
    editor.loads.setCurrentIndex(1)
    editor.method.setCurrentIndex(1)
    assert p.case.source.volts == 2.000001
    assert [q.amps for q in p.case.loads] == [1.23456789123456e-14, 0.12345678912345678]


def test_material_dialog_only_changes_the_requested_inputs(window, monkeypatch):
    p = window.project
    cfg = p.case.settings
    cfg.mesh_mm = 0.512345678901
    cfg.rho20 = 1.724345678901e-8
    cfg.copper_um = [35.012345678901]
    cfg.temperature_c = 21
    p.case.probes = ["J2.2", "J1.1"]
    p.case.heat = [Heat("J1", 1)]
    p.case.links = [Link("R1", "J1.1", "J2.1", 0.12345678912345678)]
    signature = p.signature(p.index)

    def accept(dialog):
        dialog.accept()
        return dialog.result()

    monkeypatch.setattr(Options, "exec", accept)
    window.editor.options()
    assert not window.dirty and p.signature(p.index) == signature
    dialog = Options(window, p.board, p.case)
    dialog.stack.item(0, 4).setText("0.254012345678901")
    dialog.stack.item(1, 2).setText("17.500000001")
    dialog.accept()
    assert dialog.case.settings.gaps_mm == [0.254012345678901]
    assert dialog.case.settings.copper_um == [35.012345678901, 17.500000001]
    original = dialog.case.data()
    dialog = Options(window, p.board, dialog.case)
    dialog.inputs["temperature_c"].setText("35")
    dialog.accept()
    original["settings"]["temperature_c"] = 35
    assert dialog.case.data() == original


@pytest.mark.parametrize("value", [0.0, -0.0, 1.0e-13, -0.00001, 1.23456, -2.45678])
def test_signed_display_values(value):
    text = display_value(value, 3)
    assert float(text) == (round(value, 3) if abs(value) >= 0.001 else value)
    if value == 0:
        assert text == "0.000"


def test_microamp_field_legend_hover_comparison_and_html_match_raw_values(window, tmp_path):
    p, canvas = window.project, window.view
    p.case.loads[0].amps = 1e-6
    assert not solve_cases(p, [p.index], lambda i, r: window.runs.update({i: r}))
    window.refresh()
    run = canvas.run
    row = summary_row(run)
    assert float(window.editor.readings.items["amps"][1].text()) == pytest.approx(1e-6)
    for col, name in ((3, "drop_mv"), (4, "copper_mw")):
        shown = float(window.result.compare.item(p.index, col).text())
        assert shown == pytest.approx(row[name], rel=0.005, abs=0.0)
    readings, labels = [], []
    canvas.info.connect(readings.append)

    class Legend(QPainter):
        def drawText(self, position, text):
            labels.append(text)

    for kind, field, unit in (
        ("drop", "drop_mv", "mV"),
        ("density", "density", "A/mm²"),
        ("loss", "loss_mw_mm2", "mW/mm²"),
    ):
        window.mode(kind)
        image, low, high, _ = canvas.overlay
        labels.clear()
        surface = QImage(canvas.size(), QImage.Format_ARGB32)
        with Legend(surface) as painter:
            canvas.draw_legend(painter)
        assert float(labels[-1].lstrip("≥")) == pytest.approx(high, rel=0.001, abs=0.0)
        x0, y0, x1, y1 = p.board.outline.bounds
        dx, dy = (x1 - x0) / image.width(), (y1 - y0) / image.height()
        ix, iy = int((12.3 - x0) / dx), int((8 - y0) / dy)
        x, y = x0 + (ix + 0.5) * dx, y0 + (iy + 0.5) * dy
        expected = run.probe(x, y, 0)[field]
        at = canvas.transform().map(QPointF(x, y))
        canvas.mouseMoveEvent(SimpleNamespace(position=lambda at=at: at))
        shown = float(readings[-1].split(" " + unit)[0].split()[-1])
        assert shown == pytest.approx(expected, rel=0.005, abs=0.0)
        idx = 0 if high == low else int((expected - low) / (high - low) * 255)
        assert image.pixelColor(ix, iy).getRgb() == (*COLORMAP[idx], 255)
    report = export_reports(tmp_path, [run], p.board)
    html = report.read_text("utf8")
    summary = re.search(r'<tr data-scene="0">(.*?)</tr>', html)[1]
    cells = re.findall(r"<td>([^<]*)</td>", summary)
    with (tmp_path / "comparison.csv").open(encoding="utf-8-sig", newline="") as file:
        raw = next(csv.DictReader(file))
    for col, name in ((0, "amps"), (2, "drop_mv"), (3, "copper_mw")):
        assert float(raw[name]) == row[name]
        assert float(cells[col]) == pytest.approx(row[name], rel=0.005, abs=0.0)


def test_microamp_return_plane_preserves_loss_gradient_under_current_scaling(app):
    p = Project.create()
    for case, amps in zip(p.cases, (1e-6, 1.0)):
        case.settings.thermal = False
        case.loads[0].amps, case.loads[1].amps = 0.6 * amps, 0.4 * amps
    runs = []
    assert not solve_cases(p, [0, 1], lambda i, run: runs.append(run))
    tiny, large = [field_image(p.board, r, "loss", 1, resolution=700) for r in runs]
    assert 0 <= tiny[1] < tiny[2] < 1e-13
    assert tiny[2] == pytest.approx(large[2] * 1e-12, abs=0.0, rel=1e-5)
    assert tiny[3] == large[3]
    # At fixed geometry and copper temperature, Joule loss scales as I².
    # A normalized layer image should therefore match within one palette step.
    low, high = (np.frombuffer(data[0].bits(), np.uint8).astype(np.int16) for data in (tiny, large))
    assert np.max(np.abs(low - high)) <= 4


def test_zero_and_subtraction_noise_use_one_thermal_color(app):
    p = Project.create(reference_board())
    for rise in (0.0, 1e-14):
        run = SimpleNamespace(
            fields={"temp": np.array([[-20.0, -20.0 + rise]])},
            meta={"heat": {"ambient_c": -20.0}},
        )
        for kind in ("temp", "rise"):
            image, lo, hi, clipped = field_image(p.board, run, kind, 0)
            assert lo == hi and not clipped
            assert image.pixelColor(0, 0) == image.pixelColor(1, 0)
