"""Real toolbar routes, alongside the pure search-ranking tests."""

import pytest
from PySide6.QtCore import Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QPushButton

from simulform.signals.lab import recipe
from simulform.ui.main import Window


@pytest.fixture
def home(app):
    w = Window(False)
    w.resize(1100, 630)
    w.show()
    w.activateWindow()
    app.processEvents()
    yield w
    w.close()


def test_help_returns_to_feature_search(home, app):
    w, q = home, home.quick
    assert w.help_button.text() == "Help"
    w.help_menu.actions()[0].trigger()
    assert q.hasFocus() and q.popup.isVisible()
    QTest.keyClick(q, Qt.Key_F1)
    app.processEvents()
    assert w.guide.isVisible() and not q.popup.isVisible()
    button = next(b for b in w.guide.findChildren(QPushButton) if b.text() == "压降")
    button.click()
    QTest.qWait(40)
    assert q.hasFocus() and q.popup.isVisible() and q.items.currentItem().text() == "压降"
    assert q.matches[0].blocked and "F5" in q.detail.text()
    QTest.keyClick(q, Qt.Key_Return)
    assert q.popup.isVisible() and w.view.kind == ""
    QTest.keyClick(q, Qt.Key_Escape)
    assert not q.popup.isVisible() and w.view.hasFocus()


def test_shortcuts_do_not_leak_to_board(home, app):
    w, q = home, home.quick
    w.resize(760, 560)
    app.processEvents()
    w.highlight("GND")
    before = w.view.flipped, w.view.tags
    QTest.keyClick(w.view, Qt.Key_P, Qt.ControlModifier)
    assert q.hasFocus() and not q.hint.isVisible()
    assert w.centralWidget().rect().contains(q.popup.geometry())
    QTest.keyClicks(q, "fbtestqqqq")
    QTest.keyClick(q, Qt.Key_Return)
    assert not q.matches and (w.view.flipped, w.view.tags) == before
    QTest.keyClick(q, Qt.Key_Escape)
    assert w.view.highlight == "GND" and not q.popup.isVisible()


def test_keyboard_and_mouse_open_real_panels(home, app):
    w, q = home, home.quick
    w.toggle_focus()
    q.begin("过孔电流")
    QTest.keyClick(q, Qt.Key_Return)
    assert w.result.isVisible() and w.result.tabs.currentWidget() is w.result.branch
    QTest.mouseClick(q, Qt.LeftButton)
    q.setText("负载 电流")
    app.processEvents()
    assert q.items.currentItem().text() == "负载电流"
    point = q.items.visualItemRect(q.items.currentItem()).center()
    QTest.mouseClick(q.items.viewport(), Qt.LeftButton, pos=point)
    assert not q.popup.isVisible() and w.editor.amps.hasFocus()


def test_saved_experiment_and_builtin_selection(home, monkeypatch):
    w, q = home, home.quick
    invoked = []
    monkeypatch.setattr(w, "signals", invoked.append)
    w.project.analysis["experiments"] = [recipe("i2c")]
    q.begin("工程实验")
    QTest.keyClick(q, Qt.Key_Return)
    w.project.analysis.clear()
    q.begin("ＩＩＣ 上拉")
    QTest.keyClick(q, Qt.Key_Return)
    assert invoked == [0, "i2c"]


def test_calculation_refresh_preserves_choice_and_escape(home, monkeypatch):
    w, q = home, home.quick
    stopped = []
    monkeypatch.setattr(w, "stop", lambda: stopped.append(True))
    w.job = object()
    try:
        w.set_busy(True)
        q.begin("运行全部")
        QTest.keyClick(q, Qt.Key_Return)
        QTest.keyClick(q, Qt.Key_Escape)
        assert not stopped
        q.begin("压降")
        QTest.keyClick(q, Qt.Key_Down)
        selected = q.items.currentItem().text()
    finally:
        w.job = None
        w.set_busy(False)
    assert selected == "负载压降" == q.items.currentItem().text()
    QTest.keyClick(q, Qt.Key_Return)
    assert w.result.tabs.currentWidget() is w.result.load
