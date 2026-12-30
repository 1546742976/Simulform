"""Cancellation while checking installed components must never report a pass."""

from threading import Event

import pytest
from PySide6.QtCore import QCoreApplication, QEvent, Qt
from PySide6.QtTest import QTest

from simulform.signals.schema import check_abort
from simulform.ui import engines
from simulform.ui.main import Window


@pytest.fixture
def panel(app):
    window = Window(start_demo=False)
    dialog = engines.EngineDialog(window)
    dialog.show()
    app.processEvents()
    yield dialog
    if dialog.worker:
        dialog.reject()
        assert dialog.worker.wait(15000)
        app.processEvents()
    dialog.close()
    window.close()
    window.deleteLater()
    QCoreApplication.sendPostedEvents(None, QEvent.DeferredDelete)


def finish(dialog):
    assert dialog.worker.wait(15000)
    QCoreApplication.processEvents()
    assert dialog.worker is None


@pytest.mark.parametrize("action", ["cancel", "escape", "close", "late"])
def test_cancel_single_check_and_retry(panel, monkeypatch, action):
    ready, release = Event(), Event()
    results = []
    panel.completed.connect(results.append)
    run = panel.rows["board"][2]
    check = engines.check

    def paused(key, cancel):
        ready.set()
        assert release.wait(10)
        if action == "cancel":
            check_abort(cancel)
        return "discarded result"

    monkeypatch.setattr(engines, "check", paused)
    run.click()
    try:
        assert ready.wait(10)
        if action == "late":
            release.set()
            assert panel.worker.wait(15000)  # finished is still queued.
        if action == "close":
            panel.close()
        elif action == "escape":
            QTest.keyClick(panel, Qt.Key_Escape)
        else:
            panel.exit.click()
        if action != "late":
            QCoreApplication.processEvents()
            assert not panel.exit.isEnabled()
            assert panel.isVisible()
    finally:
        release.set()
    finish(panel)
    assert results == [False]
    assert panel.isVisible() == (action != "close")
    assert panel.statuses["board"][1] == "已取消"
    assert "已取消" in panel.hint.toolTip()
    assert "discarded result" not in panel.log.toPlainText()
    assert run.isEnabled() and panel.exit.isEnabled() and panel.core.isEnabled()
    if action == "cancel":
        monkeypatch.setattr(engines, "check", check)
        run.click()
        finish(panel)
        assert results == [False, True]
        assert panel.statuses["board"][1] == "通过"
        assert "40.00 mV" in panel.log.toPlainText()


def test_cancel_repeated_core_check_keeps_only_current_results(panel, monkeypatch):
    ready, release = Event(), Event()
    results = []
    panel.completed.connect(results.append)
    monkeypatch.setattr(engines, "check", lambda key, cancel: "old result")
    panel.core.click()
    finish(panel)
    assert results == [True]
    assert "old result" in panel.log.toPlainText()

    def paused(key, cancel):
        if key == "board":
            return "current result"
        ready.set()
        assert release.wait(10)
        check_abort(cancel)

    monkeypatch.setattr(engines, "check", paused)
    panel.core.click()
    try:
        assert ready.wait(10)
        QCoreApplication.processEvents()
        panel.exit.click()
    finally:
        release.set()
    finish(panel)
    assert results == [True, False]
    assert "已取消" in panel.hint.toolTip()
    assert panel.statuses["board"] == ("ok", "通过", "current result")
    assert all(panel.statuses[key][1] == "已取消" for key in ("spice", "signals", "local"))
    assert "old result" not in panel.log.toPlainText()
    assert "current result" in panel.log.toPlainText()
