"""The current case and branch stay editable in the compact inspector."""

import pytest
from PySide6.QtCore import Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QInputDialog, QLabel, QPushButton

from simulform.project import Project
from simulform.ui.controls import Editor


@pytest.fixture
def editor(app):
    pane = Editor()
    pane.load(Project.create())
    pane.resize(298, 366)
    pane.show()
    app.processEvents()
    yield pane
    pane.close()


def test_common_fields_fit_without_scrolling(editor, app):
    viewport = editor.scroll.viewport()
    assert editor.scroll.verticalScrollBar().value() == 0
    assert editor.scroll.horizontalScrollBar().maximum() == 0
    for field in (editor.readings, editor.loads, editor.volt, editor.amps):
        assert viewport.rect().contains(field.mapTo(viewport, field.rect().topLeft()))
        assert viewport.rect().contains(field.mapTo(viewport, field.rect().bottomRight()))
    assert editor.volt.suffix().strip() == "V" and editor.amps.suffix().strip() == "A"
    captions = {w.buddy(): w.text() for w in editor.findChildren(QLabel) if w.buddy()}
    assert captions[editor.volt] == "电源电压" and captions[editor.amps] == "负载电流"
    editor.scroll.ensureWidgetVisible(editor.details)
    app.processEvents()
    assert viewport.rect().contains(editor.details.mapTo(viewport, editor.details.rect().bottomRight()))
    assert editor.rect().contains(editor.run.mapTo(editor, editor.run.rect().bottomRight()))


def test_case_and_load_menus_act_on_current_selection(editor, monkeypatch):
    project = editor.project
    before = project.data()
    names = iter(("峰值", "风扇", "机箱风扇"))
    monkeypatch.setattr(QInputDialog, "getText", lambda *a, **kw: (next(names), True))
    buttons = {b.text(): b for b in editor.findChildren(QPushButton)}
    case = [a for a in editor.case_more.menu().actions() if not a.isSeparator()]
    load = [a for a in editor.load_more.menu().actions() if not a.isSeparator()]
    QTest.keyClick(buttons["复制"], Qt.Key_Space)
    case[0].trigger()
    assert project.case.name == editor.cases.toolTip() == "峰值"
    QTest.keyClick(buttons["新增"], Qt.Key_Space)
    assert editor.loads.currentText() == "风扇"
    load[0].trigger()
    assert editor.loads.toolTip() == project.case.loads[-1].name == "机箱风扇"
    load[1].trigger()
    assert len(project.case.loads) == len(before["cases"][before["selected"]]["loads"])
    case[1].trigger()
    editor.cases.setCurrentIndex(before["selected"])
    assert project.data() == before
