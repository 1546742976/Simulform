"""Check real control destinations, command prerequisites and non-destructive lookup."""

import pytest
from PySide6.QtCore import Qt
from PySide6.QtTest import QTest

from simulform.signals.lab import MODELS, recipe, run_lab
from simulform.ui.dialogs import board_fields
from simulform.ui.features import features
from simulform.ui.lab import SignalLab
from simulform.ui.labfeatures import invoke, lab_features, requires_capture, sample_for
from simulform.ui.library import catalog
from simulform.ui.main import SAMPLES, Window
from simulform.ui.search import ranked
from simulform.ui.style import ICONS


@pytest.fixture
def home(app):
    w = Window(False)
    w.show()
    app.processEvents()
    yield w
    w.close()


@pytest.fixture
def lab(home, app):
    d = SignalLab(home, "i2c", autorun=False)
    d.show()
    d.activateWindow()
    app.processEvents()
    yield d
    d.changed = False
    d.close()


def test_both_catalogues_offer_the_actual_models_and_parameters(home, lab, monkeypatch):
    invoked = []
    monkeypatch.setattr(home, "lab_command", invoked.append)
    entries = features(home, SAMPLES)
    for rows in (entries, lab_features(lab)):
        assert all(row.icon in ICONS for row in rows)
        assert {e.title for e in catalog(None)} <= {row.title for row in rows}
        fields = [row.title for row in rows if row.group == "模型参数"]
        assert len(fields) == len(set(fields)) == sum(len(model.fields) for model in MODELS.values())
        assert "F5" in ranked("负载阶跃", rows)[0].blocked
    for text in ("I2C 上拉电阻", "信号多工况扫描", "史密斯图", "网表与测点"):
        ranked(text, entries)[0].action()
    assert invoked == ["field.i2c.pullup", "sweep", "view.smith", "circuit.net"]
    assert sample_for("view.smith") == "touchstone"
    assert requires_capture("view.smith") and not requires_capture("field.i2c.pullup")


def test_board_settings_layout_and_case_removal_are_safe(home, monkeypatch):
    w = home
    calls = []
    monkeypatch.setattr(w.editor, "options", lambda *args: calls.append(args))
    rows = features(w, SAMPLES, include_lab=False)
    indexed = {row.title: row for row in rows}
    for key, page, title, _ in board_fields():
        indexed[title].action()
        assert calls[-1] == (page, key)
    for title, compact in (("完整布局", False), ("精简布局", True)):
        indexed[title].action()
        indexed[title].action()
        assert w.compact_mode is compact
    before = list(w.project.cases)
    assert len(before) > 1
    indexed["删除当前工况"].action()
    menu = w.editor.case_more.menu()
    assert menu.isVisible() and w.project.cases == before
    menu.hide()
    monkeypatch.setattr(w.project.board, "layers", w.project.board.layers[:1])
    assert "单层板" in ranked("层间距", features(w, SAMPLES, include_lab=False))[0].blocked


def test_folded_parameter_and_circuit_tabs_open_without_discarding_edits(lab, monkeypatch):
    d = lab
    invoke(d, "hide_inputs")
    invoke(d, "hide_inputs")
    assert d.sidebar.isHidden()
    d.quick.begin("I2C 上拉电阻")
    QTest.keyClick(d.quick, Qt.Key_Return)
    assert d.sidebar.isVisible() and d.inputs.values["pullup"].hasFocus()
    d.inputs.values["pullup"].setText("2200")
    monkeypatch.setattr(d, "confirm", lambda: False)
    invoke(d, "circuit.net")
    assert d.lab_key == "i2c" and d.inputs.values["pullup"].text() == "2200"
    monkeypatch.setattr(d, "confirm", lambda: True)
    invoke(d, "circuit.mapping")
    assert d.inputs.tabs.currentIndex() == 2 and d.inputs.mapping.hasFocus()
    name = next(iter(d.inputs.passives))
    ranked(name, lab_features(d))[0].action()
    assert d.inputs.tabs.currentIndex() == 0 and d.inputs.passives[name].hasFocus()
    invoke(d, "field.patch.mesh")
    assert d.inputs.values["solver"].hasFocus()
    assert "openEMS" in ranked("patch.mesh", lab_features(d))[0].blocked


def test_waveform_tools_use_live_capture_and_keep_existing_comparison(lab):
    d = lab
    r = d.results
    assert "F5" in ranked("双游标", lab_features(d))[0].blocked
    r.set_capture(run_lab(recipe("i2c")))
    assert invoke(d, "details.events") and r.is_details_open() and r.tabs.currentWidget() is r.events
    for key, opened in (("hide_details", False), ("open_details", True)):
        assert invoke(d, key) and invoke(d, key) and r.is_details_open() == opened
    assert invoke(d, "cursor_b") and r.scope.active == 1 and r.scope.probe_visible
    assert invoke(d, "clear_probe") and not r.scope.probe_visible
    assert invoke(d, "pin") and invoke(d, "unpin")
    assert r.reference is r.scope.capture
    r.tools_menu.hide()
    for button in r.switches.values():
        button.setChecked(False)
    assert "选择通道" in ranked("波形点查", lab_features(d))[0].blocked
    ranked("显示通道 V(SDA)", lab_features(d))[0].action()
    assert r.scope.selected == ["V(SDA)"]
    assert not invoke(d, "view.eye")
    r.set_capture(run_lab(recipe("eye")))
    assert invoke(d, "view.eye") and r.view_mode.currentData() == "eye"
    assert invoke(d, "details.probe") and r.tabs.currentWidget() is r.probe
    assert invoke(d, "details.cursors") and r.tabs.currentWidget() is r.cursors
    d.invalidate()
    assert not invoke(d, "reopen_probe")


def test_save_export_and_delete_only_locate_menu_actions(lab):
    d = lab
    d.catalog.append(recipe("i2c"))
    d.entry = 0
    for command, button, label in (
        ("store", d.saved, "保存实验到工程"),
        ("config", d.exports, "实验配置 JSON"),
        ("remove", d.saved, "从工程移除此实验"),
    ):
        assert invoke(d, command)
        menu = button.menu()
        assert menu.isVisible() and menu.activeAction().text().startswith(label)
        menu.hide()
        assert d.catalog == [recipe("i2c")] and not d.project.analysis.get("experiments")


def test_plot_focus_and_cross_window_lookup_respect_the_current_experiment(home, app, monkeypatch):
    d = SignalLab(home, "xtalk", autorun=False, plot_first=True)
    d.resize(1366, 768)
    d.show()
    d.activateWindow()
    d.results.set_capture(run_lab(d.validated(), d.project))
    app.processEvents()
    scope = d.results.scope
    normal = scope.area()
    assert d.sidebar.isHidden() and not d.results.is_details_open()
    assert normal.width() >= 1200 and normal.height() >= 490
    QTest.keyClick(scope, Qt.Key_F11)
    app.processEvents()
    assert d.footer.isHidden() and scope.area().height() > normal.height()
    QTest.keyClick(scope, Qt.Key_F11)
    app.processEvents()
    assert d.footer.isVisible() and d.sidebar.isHidden()

    for accepted in (False, True):
        monkeypatch.setattr(d, "confirm", lambda accepted=accepted: accepted)
        QTest.keyClick(scope, Qt.Key_P, Qt.ControlModifier)
        assert d.quick.hasFocus()
        d.quick.setText("负载电流")
        QTest.keyClick(d.quick, Qt.Key_Return)
        QTest.qWait(30)
        assert d.isVisible() is not accepted
    assert home.editor.isVisible() and home.editor.amps.hasFocus()
