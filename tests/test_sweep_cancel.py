"""Cancel real Qt sweep workers at controlled points in a calculation or export."""

from threading import Event

import pytest
from PySide6.QtCore import QCoreApplication, QEvent, QEventLoop, Qt, QTimer
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QFileDialog

from simulform.signals.schema import check_abort
from simulform.signals.sweep import run_cases
from simulform.signals.sweep_results import export_sweep
from simulform.ui import sweep
from simulform.ui.lab import SignalLab
from simulform.ui.main import Window


@pytest.fixture
def dialog(app):
    window = Window(start_demo=False)
    lab = SignalLab(window, "tdr", autorun=False)
    panel = sweep.SweepDialog(lab, lab.validated())
    panel.show()
    app.processEvents()
    yield panel
    if panel.worker:
        panel.start()
        assert panel.worker.wait(15000)
        app.processEvents()
    panel.close()
    lab.close()
    window.close()
    window.deleteLater()
    QCoreApplication.sendPostedEvents(None, QEvent.DeferredDelete)


def finish(panel):
    loop = QEventLoop()
    replies = []

    def done(ok):
        replies.append(ok)
        loop.quit()

    panel.completed.connect(done)
    timer = QTimer()
    timer.setSingleShot(True)
    timer.timeout.connect(loop.quit)
    timer.start(15000)
    loop.exec()
    panel.completed.disconnect(done)
    assert len(replies) == 1 and panel.worker is None
    return replies[0]


@pytest.mark.parametrize("action", ["cancel", "close", "escape"])
def test_stop_discards_sweep_even_during_last_result(dialog, monkeypatch, action):
    ready, release = Event(), Event()

    def paused(cases, project, progress, cancel):
        run_cases(cases[:1], project)
        progress(1, cases[0].label)
        ready.set()
        assert release.wait(10)
        if action != "escape":
            check_abort(cancel)
        # An interruption can also arrive after the solver's final cancellation check.

    monkeypatch.setattr(sweep, "run_cases", paused)
    dialog.run_button.click()
    try:
        assert ready.wait(10)
        if action == "close":
            dialog.close()
        elif action == "escape":
            QTest.keyClick(dialog, Qt.Key_Escape)
        else:
            dialog.run_button.click()
        QCoreApplication.processEvents()  # Deliver the queued progress update after Stop.
        assert dialog.state.text() == "停止中"
        assert dialog.isVisible()
    finally:
        release.set()
    assert not finish(dialog)
    assert dialog.state.text() == "已取消"
    assert dialog.isVisible() == (action == "cancel")
    assert not dialog.cases and not dialog.results.rowCount()
    assert not dialog.output.isEnabled() and not dialog.save.isEnabled()
    assert dialog.run_button.isEnabled() and dialog.values.isEnabled()


@pytest.mark.parametrize("phase", ["partial", "complete", "error", "collision"])
def test_interrupted_export_never_publishes_partial_results(dialog, monkeypatch, tmp_path, phase):
    ready, release = Event(), Event()
    dialog.cases = run_cases(dialog.variable.vary(dialog.base, dialog.values.text()))
    dialog.display()
    assert dialog.output.isEnabled()
    original = tmp_path / "Simulform-sweep"
    original.mkdir()
    (original / "keep.txt").write_text("existing")
    monkeypatch.setattr(QFileDialog, "getExistingDirectory", lambda *_: str(tmp_path))

    def paused(target, parameter, cases, trace, cancel):
        if phase in ("complete", "collision"):
            entry = export_sweep(target, parameter, cases, trace, cancel)
        else:
            target.mkdir(exist_ok=True)
            entry = target / "intermediate.csv"
            entry.write_text("unfinished")
        ready.set()
        assert release.wait(10)
        if phase == "partial":
            check_abort(cancel)
        if phase == "error":
            raise OSError()  # An exception with no message is still an export failure.
        return entry

    monkeypatch.setattr(sweep, "export_sweep", paused)
    dialog.output.click()
    try:
        assert ready.wait(10)
        if phase == "collision":
            occupied = tmp_path / "Simulform-sweep-2"
            occupied.mkdir()
        elif phase != "error":
            dialog.run_button.click()
    finally:
        release.set()
    assert not finish(dialog)
    if phase == "collision":
        assert set(tmp_path.iterdir()) == {original, occupied}
        assert not list(occupied.iterdir())
    else:
        assert list(tmp_path.iterdir()) == [original]
    assert (original / "keep.txt").read_text() == "existing"
    assert dialog.state.text() == ("失败" if phase in ("error", "collision") else "已取消")
    assert dialog.hint.toolTip()
    assert dialog.output.isEnabled() and dialog.save.isEnabled() and dialog.results.rowCount()

    if phase == "complete":
        monkeypatch.setattr(sweep, "export_sweep", export_sweep)
        dialog.output.click()
        assert finish(dialog)
        report = tmp_path / "Simulform-sweep-2" / "sweep.html"
        assert report.is_file() and str(report) == dialog.hint.toolTip()
