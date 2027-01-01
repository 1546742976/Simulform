"""Offline help and the handoff to the PCB window's search box."""

from types import SimpleNamespace

import pytest
from PySide6.QtCore import QRect, Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QLabel, QPushButton

from simulform import __version__
from simulform.ui.guide import Guide
from simulform.ui.style import theme


def test_guide_keyboard_navigation_and_search(app):
    dialog = Guide(None, page="keys")
    requests = []
    dialog.lookup.connect(requests.append)
    dialog.show()
    app.processEvents()
    try:
        assert not dialog.isModal()
        assert dialog.tabs.currentWidget() == dialog.pages["keys"]
        keys = {w.text() for w in dialog.pages["keys"].findChildren(QLabel)}
        assert {"F1", "Ctrl+P", "Ctrl+K", "Ctrl+F", "Ctrl+L", "Ctrl+Shift+R"} <= keys
        tabs = dialog.tabs.tabBar()
        QTest.keyClick(tabs, Qt.Key_Right)
        assert dialog.tabs.currentWidget() == dialog.pages["about"]
        assert __version__ in {w.text() for w in dialog.pages["about"].findChildren(QLabel)}
        QTest.keyClick(tabs, Qt.Key_P, Qt.ControlModifier)
        assert requests == [""]
        QTest.keyClick(tabs, Qt.Key_Escape)
        assert not dialog.isVisible()
    finally:
        dialog.close()


def test_guide_keywords_only_request_a_search(app):
    dialog = Guide(None)
    requests = []
    dialog.lookup.connect(requests.append)
    dialog.show()
    app.processEvents()
    try:
        for name, terms in (
            ("start", ["演示板", "导入检查", "压降", "报告", "RC 充电"]),
            ("about", ["自检"]),
        ):
            dialog.show_page(name)
            scroll = dialog.tabs.currentWidget()
            buttons = {button.text(): button for button in scroll.findChildren(QPushButton)}
            for term in terms:
                button = buttons[term]
                scroll.ensureWidgetVisible(button)
                app.processEvents()
                assert button.isVisible() and term in button.accessibleName()
                QTest.mouseClick(button, Qt.LeftButton)
        assert requests == ["演示板", "导入检查", "压降", "报告", "RC 充电", "自检"]
        assert dialog.isVisible()
    finally:
        dialog.close()


@pytest.mark.parametrize("width,height", [(400, 340), (490, 380), (853, 440), (1536, 838)])
def test_guide_search_and_close_remain_accessible(monkeypatch, width, height, app):
    screen = SimpleNamespace(availableGeometry=lambda: QRect(0, 0, width, height))
    monkeypatch.setattr(Guide, "screen", lambda self: screen)
    dialog = Guide(None)
    dialog.show()
    initial = app.dark
    try:
        for dark in (initial, not initial):
            theme(app, dark)
            for name in ("start", "keys", "about"):
                dialog.show_page(name)
                app.processEvents()
                assert dialog.height() <= height - 36 and dialog.width() <= width - 30
                scroll = dialog.tabs.currentWidget()
                assert scroll.horizontalScrollBar().maximum() == 0
                bar = scroll.verticalScrollBar()
                if bar.maximum():
                    QTest.keyClick(scroll, Qt.Key_PageDown)
                    assert bar.value() > 0
                bar.setValue(bar.maximum())
                pinned = [
                    b
                    for b in dialog.findChildren(QPushButton)
                    if b.isVisible() and not scroll.isAncestorOf(b)
                ]
                assert {b.text().split()[0] for b in pinned} == {"功能速查", "关闭"}
                for button in pinned:
                    assert dialog.rect().contains(button.mapTo(dialog, button.rect().bottomRight()))
                dialog.show_page(name)
                assert bar.value() == 0
    finally:
        dialog.close()
        theme(app, initial)
