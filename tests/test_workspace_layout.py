"""The main menus, compact layout and quick search should reach the same controls."""

import pytest
from PySide6.QtCore import Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QFileDialog

from simulform.project import Project
from simulform.ui.main import Window


@pytest.fixture
def home(app):
    w = Window(False)
    w.resize(1366, 768)
    w.show()
    w.activateWindow()
    app.processEvents()
    yield w
    w.dirty = False
    w.close()


def test_view_menu_tracks_shortcuts_and_restores_before_resizing(home, app):
    w = home
    bar = w.bar
    assert w.strip.isVisible() and not any(a.isChecked() for a in bar.panels.values())
    assert w.view.width() == w.width() and w.view.height() > 580
    bar.layout_action.trigger()
    assert all(action.isChecked() for action in bar.panels.values())
    bar.panels["nav"].trigger()
    assert w.nav.isHidden() and not bar.panels["nav"].isChecked()
    QTest.keyClick(w.view, Qt.Key_2, Qt.ControlModifier)
    assert w.result.isHidden() and not bar.panels["result"].isChecked()
    bar.focus_action.trigger()
    assert bar.full.isChecked() and not any(a.isChecked() for a in bar.panels.values())
    w.quick.begin("恢复默认布局")
    QTest.keyClick(w.quick, Qt.Key_Return)
    app.processEvents()
    assert not bar.focus_action.isChecked() and w.strip.isVisible() and w.compact_mode
    assert all(p.isHidden() for p in w.docks.values())
    bar.layout_action.trigger()
    assert all(p.isVisible() for p in w.docks.values())
    assert all(action.isChecked() for action in bar.panels.values())
    w.resize(760, 560)
    app.processEvents()
    assert not bar.panels["nav"].isChecked() and bar.panels["editor"].isChecked()
    bar.panels["nav"].trigger()
    assert not bar.panels["editor"].isChecked() and w.nav.isVisible()
    next(a for a in bar.views.menu().actions() if a.text() == "恢复默认布局").trigger()
    app.processEvents()
    assert w.strip.isVisible() and all(p.isHidden() for p in w.docks.values())
    assert w.view.width() == 760 and w.view.height() > 370


def test_wiring_disclosure_and_search_keep_edited_pin_in_view(home, app, monkeypatch, tmp_path):
    w, editor = home, home.editor
    w.resize(760, 560)
    app.processEvents()
    assert not editor.wiring.isVisible()
    w.quick.begin("端子连接")
    QTest.keyClick(w.quick, Qt.Key_Return)
    assert editor.wiring.isVisible()
    pin, aim = editor.pin_widgets["load", "negative"]
    aim.click()
    assert editor.picking == ("load", "negative")
    editor.wiring_toggle.click()
    assert not editor.picking and not aim.isChecked()
    w.resize(1366, 768)
    app.processEvents()
    assert editor.wiring.isHidden()
    w.toggle_focus()
    invoked = []
    monkeypatch.setattr(editor, "choose", invoked.append)
    w.quick.begin(pin.accessibleName())
    QTest.keyClick(w.quick, Qt.Key_Return)
    assert invoked == [("load", "negative")] and pin.isVisible()
    w.resize(760, 560)
    app.processEvents()
    assert editor.wiring.isVisible()
    editor.wiring_toggle.click()
    project = Project.create()
    project.board.source = tmp_path / "sample.PcbDoc"
    w.install(project)
    assert editor.wiring.isVisible()
    editor.wiring_toggle.click()
    project.case.source.negative = ()
    editor.switch_case(project.index)
    assert editor.wiring.isVisible()
    w.set_layout(True)
    assert editor.isHidden() and w.strip.isVisible()


def test_collapsing_settings_cancels_picking_and_leaves_wiring_unchanged(home, app):
    w = home
    w.quick.begin("端子连接")
    QTest.keyClick(w.quick, Qt.Key_Return)
    _, aim = w.editor.pin_widgets["load", "negative"]
    before = w.project.case.loads[0].negative
    aim.click()
    assert w.editor.picking
    w.toggle_dock("editor")
    app.processEvents()
    assert not w.editor.picking and not aim.isChecked()
    pin = w.project.board.pad("J2.1")
    w.focus_pin(pin.ident)
    assert w.view.probe_visible and w.project.case.loads[0].negative == before


def test_case_selector_and_board_lookup_follow_the_open_project(home, app):
    w = home
    next_index = w.project.index + 1
    QTest.keyClick(w.strip.cases, Qt.Key_Down)
    assert w.project.index == w.editor.cases.currentIndex() == w.strip.cases.currentIndex() == next_index
    for term, name in (("Ｊ２．１", "J2.1"), ("u1", "U1")):
        w.quick.begin(term)
        QTest.keyClick(w.quick, Qt.Key_Return)
        app.processEvents()
        assert w.view.probe_visible and name in w.view.probe.title
    w.quick.begin("+5V")
    QTest.keyClick(w.quick, Qt.Key_Return)
    assert w.view.highlight == "+5V" and not w.view.probe_visible
    old = w.locations("J2.1")[0]
    w.install(Project.create())
    old.action()
    assert not w.view.probe_visible
    w.locations("J2.1")[0].action()
    assert w.view.probe_visible


def test_compact_project_menu_saves_and_shares_export(home, app, monkeypatch, tmp_path):
    w = home
    w.resize(760, 560)
    app.processEvents()
    assert not w.open_button.isVisible() and w.projects.isVisible()
    actions = w.projects.menu().actions()
    assert any("Ctrl+O" in a.text() for a in actions)
    assert any(a.menu() is w.export_button.menu() for a in actions)
    dest = tmp_path / "layout.sform"
    monkeypatch.setattr(QFileDialog, "getSaveFileName", lambda *args: (str(dest), ""))
    w.editor.amps.setValue(0.31)
    assert w.name.text().startswith("* ")
    next(a for a in actions if "Ctrl+S" in a.text()).trigger()
    assert not w.name.text().startswith("* ") and dest.is_file()
    w.editor.amps.setValue(0.41)
    w.view.setFocus()
    QTest.keyClick(w.view, Qt.Key_S, Qt.ControlModifier)
    assert not w.dirty and Project.load(dest).case.loads[0].amps == 0.41
