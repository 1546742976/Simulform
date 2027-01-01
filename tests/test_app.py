import os
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
import pytest
from PySide6.QtCore import QEventLoop, QPointF, Qt, QTimer
from PySide6.QtTest import QTest

from simulform.batch import solve_cases
from simulform.board import DesignError
from simulform.project import Project
from simulform.results import Run, export_reports
from simulform.ui.dialogs import Options, Pins
from simulform.ui.main import Window


def wait_for(signal, fn, timeout=30000):
    loop = QEventLoop()
    data = []

    def done(*args):
        data.append(args)
        loop.quit()

    signal.connect(done)
    timer = QTimer()
    timer.setSingleShot(True)
    timer.timeout.connect(loop.quit)
    timer.start(timeout)
    fn()
    if not data:
        loop.exec()
    signal.disconnect(done)
    assert data, "timed out"
    return data[0]


def test_workflow(app, tmp_path):
    w = Window(start_demo=False)
    w.resize(1280, 800)
    w.show()
    w.bar.shortcuts["editor"].click()
    app.processEvents()
    assert w.editor.volt.lineEdit().width() > 45 and w.editor.amps.lineEdit().width() > 45
    assert w.project.case.name == "额定"
    cases = w.project.data()
    p = tmp_path / "测试板.sform"
    w.project.save(p)
    assert Project.load(p).data() == cases
    (ok,) = wait_for(w.completed, w.all_cases)
    assert ok and len(w.runs) == 3
    r = w.runs[2]
    assert r.meta["heat"]["peak"][2] == pytest.approx(33.59, abs=0.2)
    for key in ("density", "drop", "volts", "loss", "temp", "rise", ""):
        w.mode(key)
        app.processEvents()
        assert bool(w.view.overlay) == bool(key)
        assert not w.view.grab().isNull()
    v = w.view
    xy = QPointF(*w.project.board.pad("J2.1").pos)
    screen = v.transform().map(xy)
    assert v.hit(v.xy(screen)).name == "J2.1"
    QTest.mouseClick(w.editor.pin_widgets["load", "positive"][1], Qt.LeftButton)
    QTest.mouseClick(v, Qt.LeftButton, Qt.NoModifier, screen.toPoint())
    assert w.project.case.loads[0].positive == ("J2.1",)
    assert v.highlight == "+5V"
    v.zoom(1.5, screen)
    assert (v.xy(screen) - xy).manhattanLength() < 1.0e-6
    v.flip()
    assert v.flipped and v.layer == 3
    v.flip()
    v.fit()
    w.nav.search.setText("U1.17")
    assert w.nav.nets.count() == 1
    w.nav.locate(w.nav.nets.item(0))
    assert v.selected.name == "U1.17"
    assert w.project.index == 1
    w.editor.amps.setValue(1.33)
    assert w.runs[1].matches(w.project, 1) is False
    assert w.result.compare.item(1, 2).text() == "待重算" and not w.view.run
    list(w.runs)

    def cancel():
        w.current()
        QTimer.singleShot(5, w.stop)

    assert wait_for(w.completed, cancel) == (False,)
    assert 1 not in w.runs and 0 in w.runs and not w.view.run
    w.editor.duplicate()
    w.editor.amps.setValue(2.0)
    assert w.project.cases[1].loads[0].amps == 1.33
    w.editor.remove_case()
    assert len(w.project.cases) == 3
    w.dirty = False
    wait_for(w.imported, lambda: w.open_file(p))
    assert w.project.data() == cases
    w.close()


def test_options(app):
    p = Project.create()
    w = Options(None, p.board, p.case)
    w.inputs["h_top"].setText("70")
    w.accept()
    assert w.case.settings.h_top == 70 and p.case.settings.h_top == 12.0
    d = Pins(None, p.board, ("J1.1",), "端子")
    d.filter.setText("J1.1")
    assert sum(not i.isHidden() for i in d.items) == 1
    d.clear()
    assert not d.selected


def test_batch_keeps_valid_and_roundtrips(tmp_path):
    p = Project.create()
    p.cases[1].loads[0].negative = ()
    got = {}
    errors = solve_cases(p, range(3), lambda i, r: got.update({i: r}))
    assert set(errors) == {1} and set(got) == {0, 2}
    report = export_reports(tmp_path, list(got.values()))
    loaded = Run.load(tmp_path / "case-02")
    assert loaded.matches(p, 2)
    assert loaded.probe(10.0, 24.0, 0)["volts"] > 4.95
    assert loaded.probe(1.0, 1.0, 0) is None
    assert "J3" in report.read_text("utf8")
    assert (tmp_path / "case-02/branches.csv").is_file()
    with pytest.raises(DesignError):
        p.save(tmp_path / "sample.PcbDoc")


def test_measurements_and_guards(app, tmp_path):
    from simulform.measure import compare, template
    from simulform.results import write_rows
    from simulform.ui.measure import Measurements

    p = Project.create()
    runs = []
    assert not solve_cases(p, range(3), lambda _, result: runs.append(result))
    d = Measurements(None, runs)
    d.show_file(Path("examples/known-offset.csv"))
    assert d.raw.rowCount() == 6 and d.score.rowCount() == 2
    assert [x["offset"] for x in d.summary] == pytest.approx([0.01, 0.005], abs=2e-7)
    assert all(x["post_rmse"] < 1.0e-7 and x["test_count"] == 1 for x in d.summary)
    r = runs[0]
    r.meta["condition"] = "+5V"
    r.meta["loads"][0]["name"] = "-返回"
    rows = list(template([r]))
    for item in rows:
        if item["metric"] == "voltage":
            item["value"] = 5000
            item["unit"] = "mV"
    f = tmp_path / "读数.csv"
    write_rows(f, rows)
    _data, stats = compare(f, [r])
    assert len(stats) == 2 and stats[0]["rmse"] < 1.0e-6
    rows[0].update(value=0, split="fit")
    write_rows(f, rows)
    with pytest.raises(DesignError, match="同时用于校准"):
        compare(f, [r])
    rows[0].update(split="test", unit="mW")
    write_rows(f, rows)
    with pytest.raises(DesignError, match="测量单位"):
        compare(f, [r])


def test_project_bad_input():
    p = Project.create()
    for value in [
        [],
        [dict(name="支路", positive=["bad"], negative=[], amps=1)],
        [dict(name="支路", positive=[], negative=[], amps=float("nan"))],
    ]:
        d = p.data()
        d["cases"][0]["loads"] = value
        with pytest.raises(DesignError):
            Project.from_data(d)
    p.cases[0].loads[0].positive = ()
    assert Project.from_data(p.data()).cases[0].loads[0].positive == ()


def test_layout_readouts_theme_keyboard(app, tmp_path):
    initial = app.dark
    w = Window(False)
    w.show()
    w.resize(1366, 768)
    w.bar.layout_action.trigger()
    got = {}
    assert not solve_cases(w.project, [1], lambda i, r: got.update({i: r}))
    w.runs = got
    w.refresh()
    app.processEvents()
    assert w.status.text() == "计算完成"
    assert w.editor.readings.items["min_v"][1].text() == "4.9779"
    assert not w.editor.scroll.horizontalScrollBar().maximum()
    assert w.editor.readings.height() >= 100 and w.editor.readings.isVisible()
    for key in ["min_v", "drop_mv", "amps", "peak_c"]:
        QTest.mouseClick(w.editor.readings.items[key][0], Qt.LeftButton)
        assert w.view.overlay is not None
        assert w.editor.readings.items[key][0].isChecked()
        assert sum(b.isChecked() for b in w.editor.readings.fields.values()) == 1
    assert w.view.kind == "temp"
    assert w.result.peaks.rowCount() > 0
    assert w.result.hot[0]["temperature_c"] == pytest.approx(got[1].meta["heat"]["peak"][2])
    w.result.jump_peak(0, 0)
    assert w.view.peak
    w.mode("")
    assert not any(b.isChecked() for b in w.editor.readings.fields.values())
    QTest.keyClick(w.view, Qt.Key_T)
    assert not w.view.tags and not w.bar.tags.isChecked()
    w.bar.tags.trigger()
    assert w.view.tags
    w.view.fit()
    QTest.mouseClick(w.theme_switch, Qt.LeftButton)
    app.processEvents()
    assert app.dark != initial and w.view.run is got[1]
    assert not w.grab().isNull()
    for width, height in [(1100, 690), (800, 580), (1480, 920)]:
        w.resize(width, height)
        app.processEvents()
        assert w.size().width() == width and w.view.width() > 340
        assert w.bar.combo.isVisible() == (width < 1150)
        assert w.editor.scroll.horizontalScrollBar().maximum() == 0
        if width == 800:
            assert not w.nav.isVisible()
            w.search()
            assert w.nav.isVisible() and not w.editor.isVisible()
            w.toggle_dock("editor")
            assert w.editor.isVisible()
    w.toggle_focus()
    assert all(q.isHidden() for q in w.docks.values())
    w.toggle_focus()
    assert w.nav.isVisible()
    w.search()
    QTest.keyClicks(w.nav.search, "fbtest")
    assert w.nav.search.text() == "fbtest"
    assert not w.view.flipped and w.view.tags
    w.nav.search.clear()
    QTest.keyClicks(w.nav.search, "U1.17")
    QTest.keyClick(w.nav.search, Qt.Key_Return)
    assert w.view.selected.name == "U1.17"
    w.editor.amps.setValue(0.44)
    assert w.editor.readings.items["min_v"][1].text() == "—" and w.status.text() == "待重算"
    assert not w.editor.readings.items["drop_mv"][0].isEnabled()
    w.toggle_theme()
    assert app.dark == initial
    w.dirty = False
    w.close()


def test_layers_and_zoom(app):
    w = Window(False)
    w.show()
    w.bar.shortcuts["nav"].click()
    app.processEvents()
    layers = w.nav.layers

    def hit(k, x):
        pos = layers.visualItemRect(layers.item(k)).center()
        pos.setX(x)
        QTest.mouseClick(layers.viewport(), Qt.LeftButton, Qt.NoModifier, pos)
        app.processEvents()

    hit(1, 51)
    assert w.view.layer == 1 and w.view.visible == {0, 1}
    hit(1, layers.width() - 15)
    assert w.view.layer == 0 and w.view.visible == {0}
    hit(0, layers.width() - 14)
    assert w.view.visible == {0}
    w.nav.all_layers()
    assert len(w.view.visible) == 4
    w.nav.one_layer()
    assert len(w.view.visible) == 1
    w.close()


def test_signal_form_and_board_selection(app):
    from simulform.signals.bridge import validate_mapping
    from simulform.signals.circuit import Experiment, compile_net
    from simulform.signals.examples import EXAMPLES, example
    from simulform.ui.lab import SignalLab
    from simulform.ui.labinputs import CircuitInputs
    from simulform.ui.pickcircuit import SelectionDialog

    for key in EXAMPLES:
        e = example(key)
        widget = CircuitInputs(e)
        from_screen = Experiment.from_data(widget.data(e.name)["config"])
        assert compile_net(from_screen) == compile_net(e)
        widget.deleteLater()
    w = Window(False)
    d = SignalLab(w, autorun=False)
    picker = SelectionDialog(d)
    i = next(i for i, p in enumerate(picker.parts) if p.ref == "R1")
    picker.list.item(i, 0).setCheckState(Qt.Checked)
    assert picker.ground.currentText() == "GND" and picker.drive.currentText() == "ADC"
    picker.list.item(i, 5).setText("1k")
    picker.choose()
    d.install({"type": "circuit", "config": picker.experiment.data()})
    e = Experiment.from_data(d.data()["config"])
    assert validate_mapping(e, w.project)["mapping"]["IN"]["net"] == "ADC"
    d.inputs.mapping.setPlainText("IN = D404.1")
    assert not d.store() and d.details.isHidden() is False
    d.changed = False
    d.close()
    w.close()


def test_failed_check_details_reset_after_a_passing_run(app):
    from simulform.signals.lab import recipe
    from simulform.ui.lab import SignalLab

    owner = Window(False)
    lab = SignalLab(owner, "xtalk", False)
    lab.show()
    app.processEvents()
    assert wait_for(lab.completed, lab.start) == (True,)
    assert lab.status.text() == "1 项检查未通过"
    assert lab.details.isVisible() and "远端串扰 FEXT" in lab.hint.toolTip()
    assert "远端串扰 FEXT" in lab.results.note.toPlainText()
    data = recipe("xtalk")
    data["config"]["params"]["limit"] = 0.2
    lab.install(data)
    assert wait_for(lab.completed, lab.start) == (True,)
    assert lab.status.text() == "已完成" and not lab.details.isVisible()
    assert "远端串扰" not in lab.hint.toolTip()
    assert "未通过的检查" not in lab.results.note.toPlainText()
    lab.close()
    owner.close()


def test_load_dialog_shows_incremental_impedance_and_voltage(app):
    from simulform.ui.lab import SignalLab
    from simulform.ui.pickcircuit import LoadDialog

    w = Window(False)
    w.project.case.settings.thermal = False
    assert not solve_cases(w.project, [1], lambda i, r: w.runs.update({i: r}))
    lab = SignalLab(w, autorun=False)
    dlg = LoadDialog(lab)
    dlg.port.setCurrentIndex(1)
    assert "35.139 mΩ" in dlg.port_summary.text() and "7.772 mV" in dlg.port_summary.text()
    dlg.cap.setText("22µF")
    dlg.choose()
    assert "Cdec POS NEG 2.2e-05" in dlg.experiment.circuit
    dlg.close()
    lab.close()
    w.close()


def test_rf_inactive_settings_and_units_preserve_the_draft(app):
    from simulform.signals.lab import recipe, run_lab
    from simulform.signals.touchstone import attach_network
    from simulform.ui.lab import SignalLab

    w = Window(False)
    d = SignalLab(w, "touchstone", False)
    d.show()
    d.inputs.values["out_port"].setText("2")
    d.inputs.values["delay_out"].setText("100ps")
    d.inputs.values["monitor"].setText("100MHz")
    assert d.validated()["config"]["params"]["monitor"] == 1e8
    d.inputs.attach(attach_network("examples/rf/load.s1p"))
    d.edited()
    assert d.inputs.values["out_port"].isHidden()
    data = d.validated()
    assert data["config"]["params"]["out_port"] == data["config"]["params"]["delay_out"] == 0
    assert "S11" in run_lab(data).values
    d.inputs.remove_file()
    assert d.validated()["config"]["params"]["out_port"] == 2
    d.install(recipe("rfline"))
    f = d.inputs.values
    f["launch_mm"].setText("2500µm")
    f["reference"].setCurrentIndex(f["reference"].findData("trl"))
    assert f["zref"].isHidden()
    f["kind"].setCurrentIndex(f["kind"].findData("ideal"))
    assert f["launch_mm"].isHidden() and f["reference"].isHidden()
    assert d.validated()["config"]["params"]["reference"] == "real"
    assert "S21" in run_lab(d.validated()).values
    f["kind"].setCurrentIndex(f["kind"].findData("microstrip"))
    assert d.validated()["config"]["params"]["launch_mm"] == 2.5
    d.install(recipe("sine"))
    d.inputs.values["hz"].setText("0.001MHz")
    assert d.validated()["config"]["source"]["hz"] == 1000
    d.changed = False
    d.close()
    w.close()


def test_scope_update_reopen_and_export(app, tmp_path, monkeypatch):
    from PySide6.QtWidgets import QFileDialog

    from simulform.signals.lab import cli
    from simulform.signals.ngspice import find_engine
    from simulform.ui.lab import SignalLab

    try:
        find_engine()
    except DesignError:
        pytest.skip("ngspice not installed")
    w = Window(False)
    d = SignalLab(w, "lowpass", autorun=False)
    d.resize(1230, 760)
    d.show()
    app.processEvents()
    assert wait_for(d.completed, d.run_button.click) == (True,)
    v = d.results
    scope = v.scope
    first = scope.capture.stats()["V(OUT)"]["minus_3db_hz"]
    assert first == pytest.approx(159.155, rel=0.001)
    QTest.mouseClick(v.keep, Qt.LeftButton)
    d.inputs.passives["R1"].setText("2k")
    assert scope.stale and not d.reports_action.isEnabled()
    assert wait_for(d.completed, d.start) == (True,)
    second = scope.capture.stats()["V(OUT)"]["minus_3db_hz"]
    assert second == pytest.approx(first / 2, rel=0.001)
    assert "V(OUT) 幅值" in scope.comparison
    assert v.keep.isChecked()
    v.tabs.setCurrentIndex(1)
    xpos = scope.cursors[0]
    QTest.mouseClick(scope, Qt.LeftButton, pos=scope.rect().center())
    assert scope.cursors[0] != xpos and v.cursors.rowCount() == 4
    original = scope.stop - scope.start
    scope.zoom(2.0)
    assert scope.stop - scope.start == pytest.approx(original / 2)
    QTest.keyClick(scope, Qt.Key_Home)
    assert scope.stop - scope.start == pytest.approx(original)
    for width, height in [(800, 565), (1366, 768)]:
        d.resize(width, height)
        app.processEvents()
        assert d.width() == width and scope.width() > 322 and not d.grab().isNull()
    monkeypatch.setattr(QFileDialog, "getExistingDirectory", lambda *args: str(tmp_path))
    d.export()
    for name in ("signals.html", "waveforms.csv", "metrics.csv", "experiment.json", "solver.cir"):
        assert (tmp_path / "Simulform-signals" / name).is_file()
    assert d.store() and w.dirty
    path = tmp_path / "板图与信号.sform"
    w.project.save(path)
    assert Project.load(path).analysis["experiments"][0]["config"]["circuit"].endswith("C1 OUT 0 1u")
    assert cli("project", tmp_path / "cli", path) == 0
    assert (tmp_path / "cli/capture.json").is_file()
    d.choose("divider")
    if d.solver:
        assert wait_for(d.completed, lambda: None) == (True,)
    assert scope.capture.axis == "point" and not v.tabs.isTabVisible(1)
    assert not scope.grab().isNull()
    d.close()
    w.dirty = False
    w.close()


def test_elf_round_trip_and_scope(app, tmp_path, monkeypatch):
    from PySide6.QtWidgets import QFileDialog

    from simulform.firmware.images import STM
    from simulform.ui.lab import SignalLab

    w = Window(False)
    d = SignalLab(w, "stm32f407", False)
    d.resize(900, 605)
    d.show()
    app.processEvents()
    monkeypatch.setattr(
        QFileDialog, "getOpenFileName", lambda *args: ("examples/firmware/stm32f407.elf", "")
    )
    d.inputs.open_elf.click()
    assert d.inputs.image["sha256"] == STM.digest and d.changed
    assert wait_for(d.completed, d.start) == (True,)
    s = d.results.scope
    assert (s.cursors[1] - s.cursors[0]) * 1e6 == pytest.approx(69.315, abs=0.001)
    assert d.results.events.rowCount() >= 5
    before = s.cursors[:]
    d.results.events.cellClicked.emit(3, 0)
    assert s.cursors != before
    assert d.store()
    file = tmp_path / "固件回读.sform"
    w.project.save(file)
    d.inputs.clear_elf()
    assert not d.inputs.image
    d.install(Project.load(file).analysis["experiments"][0])
    assert d.data()["firmware"]["sha256"] == STM.digest
    d.inputs.values["feedback"].setCurrentIndex(1)
    assert wait_for(d.completed, d.start) == (True,)
    assert not s.capture.info["checks"]["feedback"] and not s.grab().isNull()
    d.changed = False
    w.dirty = False
    d.close()
    w.close()


def test_lab_search_keyboard_and_preview(app, monkeypatch):
    from simulform.signals.lab import TITLES, recipe
    from simulform.ui.lab import SignalLab
    from simulform.ui.library import Library

    w = Window(False)
    w.project.analysis["experiments"] = [recipe("pair")]
    d = Library(w, w.project)
    d.resize(710, 430)
    d.show()
    app.processEvents()
    assert set(d.chart.data) == set(TITLES)
    assert {e.key for e in d.source} == {0, *TITLES}
    assert not d.chart.curve and d.items.count() == len(TITLES) + 1
    for word, key in (
        ("I²C", "i2c"),
        ("I2C", "i2c"),
        ("rs-485", "rs485"),
        ("ESP32 C3", "esp32c3"),
        ("三角", "triangle"),
    ):
        d.query.setText(word)
        assert d.matches[0].key == key and d.chart.curve and not d.chart.grab().isNull()
    d.query.setText("xxxqqq")
    QTest.keyClick(d.query, Qt.Key_Return)
    assert not d.go.isEnabled() and d.key is None
    d.query.setText("交叉")
    assert len(d.matches) == 2 and d.matches[0].key == 0
    QTest.keyClick(d.query, Qt.Key_Down)
    assert d.items.currentRow() == 1 and d.chart.curve
    QTest.keyClick(d.query, Qt.Key_Return)
    assert d.result() == 1 and d.key == "pair"

    s = SignalLab(w, "step", False)
    monkeypatch.setattr("simulform.ui.lab.pick", lambda *args: 0)
    assert wait_for(s.completed, s.finder.click) == (True,)
    assert s.entry == 0 and s.results.scope.capture.info["model"] == "pair"
    s.close()
    seen = []
    monkeypatch.setattr("simulform.ui.library.pick", lambda *args: "fe310")
    monkeypatch.setattr(w, "signals", lambda key: seen.append(key))
    w.find_lab()
    assert seen == ["fe310"]
    w.close()


def test_advanced_scope_and_pin_routes(app, tmp_path, monkeypatch):
    from PySide6.QtWidgets import QFileDialog

    from simulform.signals.lab import recipe, run_lab
    from simulform.signals.route import TARGETS
    from simulform.ui.lab import SignalLab
    from simulform.ui.pairroutes import PairRoutes

    w = Window(False)
    d = SignalLab(w, "pcie", False)
    d.resize(800, 560)
    d.show()
    app.processEvents()
    assert wait_for(d.completed, d.start) == (True,)
    view = d.results
    probe = view.chart
    assert view.view_mode.currentData() == "eye" and probe.isVisible()
    assert not probe.grab().isNull() and probe.renderer.isValid()
    i = probe.current
    QTest.keyClick(probe, Qt.Key_Right)
    assert probe.current == i + 1
    QTest.mouseClick(probe, Qt.LeftButton, Qt.NoModifier, probe.rect().center())
    assert abs(probe.chart.axis[probe.current] - 1) < 0.3
    view.view_mode.setCurrentIndex(2)
    assert view.view_mode.currentData() == "response" and "频率" in probe.read()
    view.events.cellClicked.emit(1, 0)
    assert view.view_mode.currentData() == "" and view.scope.isVisible()
    d.install(recipe("xtalk"))
    r = PairRoutes(d, TARGETS["xtalk"])
    r.show()
    app.processEvents()
    assert {r.rows[k][0].currentData() for k in ("P", "N")} == {"SDA", "SCL"}
    assert not r.preview.grab().isNull()
    r.pick("P", "J4.4", False)
    assert r.rows["P"][1].currentData() == "J4.4"
    r.flip("P")
    r.choose()
    assert set(r.result_routes) == {"P", "N"}
    d.routes = r.result_routes
    assert wait_for(d.completed, d.start) == (True,)
    assert len(view.scope.capture.info["routes"]) == 2
    assert not any("π 型" in item for item in view.scope.capture.info["warnings"])
    assert d.store()
    src = tmp_path / "测试网络"
    run_lab(recipe("touchstone")).export(src)
    monkeypatch.setattr(QFileDialog, "getOpenFileName", lambda *args: (str(src / "network.s2p"), ""))
    assert wait_for(d.completed, d.load) == (True,)
    assert view.view_mode.currentData() == "smith" and d.network_action.isEnabled()
    assert d.store()
    saved = tmp_path / "多类实验.sform"
    w.project.save(saved)
    copy = Project.load(saved)
    assert run_lab(copy.analysis["experiments"][-1]).info["file"]["name"] == "network.s2p"
    monkeypatch.setattr(QFileDialog, "getSaveFileName", lambda *args: (str(tmp_path / "回读.ts"), ""))
    d.network_save()
    assert (tmp_path / "回读.ts").is_file()
    d.inputs.remove_file()
    assert not d.network_action.isEnabled() and probe.stale
    d.install(recipe("patch"))
    assert wait_for(d.completed, d.start) == (True,)
    assert view.view_mode.currentData() == "polar"
    view.view_mode.setCurrentIndex(3)
    assert probe.chart.mode == "impedance"
    d.changed = w.dirty = False
    d.close()
    w.close()


def test_many_ports_select_channels(app):
    import numpy as np

    from simulform.signals.rf_view import network_capture
    from simulform.signals.touchstone import Network
    from simulform.ui.channels import Channels
    from simulform.ui.wavepane import WavePane

    c = network_capture(Network([1e6, 2e6], np.zeros((2, 16, 16))), engine="test", p=0, q=1)
    pane = WavePane()
    pane.set_capture(c)
    assert len(pane.switches) == 4
    pane.view_mode.setCurrentIndex(0)
    dlg = Channels(pane, pane.scope)
    dlg.set_checks("none")
    dlg.filter.setText("S16,15 幅值")
    dlg.set_checks("found")
    assert dlg.selected() == ["S16,15 幅值"]
    pane.set_legend(dlg.selected())
    assert pane.scope.selected == ["S16,15 幅值"]
    assert not pane.grab().isNull()
    dlg.close()
    pane.close()


def test_components_self_test_and_bad_archive(app, tmp_path, monkeypatch):
    from simulform.engines import COMPONENTS
    from simulform.firmware import packages
    from simulform.ui.engines import EngineDialog

    w = Window(False)
    d = EngineDialog(w)
    d.show()
    app.processEvents()
    assert d.rows["board"][2].isEnabled()
    assert wait_for(d.completed, lambda: d.rows["board"][2].click()) == (True,)
    assert d.statuses["board"][1] == "通过" and "40.00 mV" in d.log.toPlainText()
    d.rows["board"][1].click()
    assert "Simulform" in d.log.toPlainText()
    monkeypatch.setenv("SIMULFORM_OPENEMS_PYTHON", str(tmp_path / "missing"))
    d.scan()
    assert not d.rows["openems"][2].isEnabled() and d.statuses["openems"][1] == "未配置"
    monkeypatch.setattr("simulform.ui.engines.check", lambda key, cancel: key + " ok")
    assert wait_for(d.completed, d.core.click) == (True,)
    assert all(d.statuses[k][1] == "通过" for k, item in COMPONENTS.items() if not item.optional)
    monkeypatch.setattr(packages, "root_dir", lambda: tmp_path)
    broken = tmp_path / "假的.zip"
    broken.write_bytes(b"broken")
    assert wait_for(d.completed, lambda: d.start(archive=broken)) == (False,)
    assert "校验值" in d.log.toPlainText() and not list((tmp_path / "engines").iterdir())
    assert not w.dirty and w.project.path is None
    d.close()
    w.close()


def test_builtin_workflows_and_direct_file(app, monkeypatch, tmp_path):
    from PySide6.QtCore import QMimeData, QUrl
    from PySide6.QtGui import QDragEnterEvent, QDropEvent

    from simulform.firmware.renode import root_dir
    from simulform.ui.lab import SignalLab
    from simulform.ui.main import SAMPLES, is_lab_file

    w = Window(False)
    seen = []
    monkeypatch.setattr(w, "signals", lambda key: seen.append(key))
    for name in SAMPLES.values():
        w.open_example(name)
        assert seen[-1] == 0 and w.project.path is None and w.project.analysis["experiments"]
    assert is_lab_file("电路.CIR") and is_lab_file("test.S16P") and not is_lab_file("data.json")
    before = w.project
    w.dirty = True
    path = root_dir() / "examples/rf/lowpass.s2p"
    w.open_file(path)
    assert seen[-1] == path and w.project is before and w.dirty
    w.dirty = False
    d = SignalLab(w, "step", False)
    d.show()
    app.processEvents()
    mime = QMimeData()
    mime.setUrls([QUrl.fromLocalFile(str(path))])
    enter = QDragEnterEvent(d.rect().center(), Qt.CopyAction, mime, Qt.LeftButton, Qt.NoModifier)
    d.dragEnterEvent(enter)
    assert enter.isAccepted()
    drop = QDropEvent(QPointF(d.rect().center()), Qt.CopyAction, mime, Qt.LeftButton, Qt.NoModifier)
    assert wait_for(d.completed, lambda: d.dropEvent(drop)) == (True,)
    assert drop.isAccepted() and d.results.view_mode.currentData() == "smith"
    d.load_path(tmp_path / "missing.S1P")
    assert d.status.text() == "导入失败"
    d.close()
    w.close()


def test_sweep_applies_without_mutating_or_losing_the_draft(app, tmp_path, monkeypatch):
    from PySide6.QtWidgets import QFileDialog

    from simulform.signals.lab import run_lab
    from simulform.ui.lab import SignalLab
    from simulform.ui.sweep import SweepDialog

    w = Window(False)
    d = SignalLab(w, "pcie", False)
    d.name.setText("边沿")
    d.edited()
    before = d.validated()
    dialog = SweepDialog(d, before)
    dialog.resize(770, 540)
    dialog.show()
    app.processEvents()
    assert dialog.variable.key == "edge"
    assert wait_for(dialog.completed, dialog.run_button.click) == (True,)
    assert dialog.trace.currentText() == "V(RX)" and len(dialog.scope.selected) == 3
    assert dialog.results.columnCount() == 4
    assert not dialog.grab().isNull()
    first = next(iter(dialog.buttons.values()))
    first.click()
    assert len(dialog.scope.selected) == 2
    dialog.save.click()
    assert len(w.project.analysis["experiments"]) == 3
    dialog.store()
    assert len(d.catalog) == 3 and w.dirty and d.changed and d.validated() == before
    target = tmp_path / "多工况.sform"
    w.project.save(target)
    restored = Project.load(target)
    assert len(restored.analysis["experiments"]) == 3
    assert run_lab(restored.analysis["experiments"][0], restored).info["checks"]["eye"]
    monkeypatch.setattr(QFileDialog, "getExistingDirectory", lambda *args: str(tmp_path))
    assert wait_for(dialog.completed, dialog.output.click) == (True,)
    assert (tmp_path / "Simulform-sweep" / "sweep.html").is_file()
    dialog.values.setText("10p,10p")
    dialog.run_button.click()
    assert not dialog.output.isEnabled() and not dialog.save.isEnabled() and "重复" in dialog.hint.text()
    dialog.values.setText("1p,20p")
    assert wait_for(dialog.completed, dialog.run_button.click) == (False,)
    assert len(dialog.scope.selected) == 1 and dialog.output.isEnabled()
    dialog.values.setText(",".join(f"{i}.12345678p" for i in range(15, 23)))
    assert wait_for(dialog.completed, dialog.run_button.click) == (True,)
    app.processEvents()
    assert len(dialog.buttons) == 8 and dialog.width() <= 770
    assert dialog.legend.horizontalScrollBar().maximum() > 0
    dialog.close()
    d.changed = w.dirty = False
    d.close()
    w.close()


def test_adaptive_inputs_follow_selected_model(app):
    from simulform.signals.lab import MODELS, TITLES, recipe
    from simulform.ui.lab import SignalLab

    w = Window(False)
    d = SignalLab(w, "step", False)
    d.show()
    for key in TITLES:
        data = recipe(key)
        d.install(data)
        assert d.validated()["type"] == data["type"]
        if key in MODELS:
            assert d.validated()["config"]["params"].keys() == data["config"]["params"].keys()
    d.install(recipe("patch"))
    app.processEvents()
    fields = d.inputs.values
    assert fields["length"].isVisible() and not fields["pad"].isVisible()
    fields["length"].setText("-")
    fields["geometry"].setCurrentIndex(fields["geometry"].findData("board"))
    assert fields["pad"].isVisible() and not fields["length"].isVisible()
    assert d.validated()["config"]["params"]["length"] == 32
    d.install(recipe("tdr"))
    app.processEvents()
    assert d.inputs.values["rl"].isHidden()
    d.inputs.values["load"].setCurrentIndex(d.inputs.values["load"].findData("resistor"))
    assert not d.inputs.values["rl"].isHidden()
    d.install(recipe("skew"))
    f = d.inputs.values
    f["termination"].setCurrentIndex(f["termination"].findData("odd"))
    assert f["rs"].isHidden() and f["rl"].isHidden()
    from simulform.signals.touchstone import attach_network

    for path, need_pairs in [("lowpass.s2p", False), ("pair.s4p", True), ("mixed.ts", False)]:
        data = recipe("pcie")
        data["network"] = attach_network("examples/rf/" + path)
        d.install(data)
        app.processEvents()
        assert d.inputs.values["pin_order"].isVisible() == need_pairs
    d.inputs.remove_file()
    assert d.inputs.values["pin_order"].isHidden() and d.inputs.values["length_mm"].isVisible()
    d.changed = False
    d.close()
    w.close()
