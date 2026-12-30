"""Exercise the lab at 150% scaling, with and without a reserved taskbar."""

import os
from types import SimpleNamespace

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest
from PySide6.QtCore import QRect, Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QPushButton, QScrollArea, QSplitter, QTabWidget

from simulform.signals.lab import recipe, run_lab
from simulform.signals.sweep import run_cases
from simulform.ui.engines import EngineDialog
from simulform.ui.lab import SignalLab
from simulform.ui.library import Library
from simulform.ui.main import Window
from simulform.ui.sweep import SweepDialog


@pytest.fixture(params=[(853, 440), (853, 480), (911, 512), (1366, 768)])
def desktop(request, monkeypatch, app):
    width, height = request.param
    screen = SimpleNamespace(availableGeometry=lambda: QRect(0, 0, width, height))
    for cls in (Window, SignalLab, Library, SweepDialog, EngineDialog):
        monkeypatch.setattr(cls, "screen", lambda self: screen)
    owner = Window(start_demo=False)
    owner.show()
    app.processEvents()
    yield owner, width, height
    owner.close()
    app.processEvents()


def check_layout(dialog, width, height, *controls):
    QApplication.processEvents()
    assert dialog.minimumSizeHint().height() <= dialog.height() <= height - 36
    assert dialog.minimumSizeHint().width() <= dialog.width() <= width - 24
    for control in controls:
        assert control.isVisible()
        assert dialog.rect().contains(control.mapTo(dialog, control.rect().bottomRight()))
        hit = dialog.childAt(control.mapTo(dialog, control.rect().center()))
        assert hit is control or (hit is not None and control.isAncestorOf(hit))


def show_readings(panel, height):
    if height < 600:
        assert isinstance(panel, QTabWidget)
        bar = panel.tabBar()
        QTest.mouseClick(bar, Qt.LeftButton, Qt.NoModifier, bar.tabRect(1).center())
        assert panel.currentIndex() == 1
    else:
        assert isinstance(panel, QSplitter)
    QApplication.processEvents()


def test_lab_search_waveforms_and_sweep_fit(desktop):
    owner, width, height = desktop
    lab = SignalLab(owner, "step", autorun=False)
    lab.show()
    back = next(w for w in lab.findChildren(QPushButton) if w.text() == "返回板图")
    check_layout(lab, width, height, lab.run_button, lab.inputs.scroll, back)
    for index, editors in ((1, (lab.inputs.net, lab.inputs.probes)), (2, (lab.inputs.mapping,))):
        tabs = lab.inputs.tabs
        tabs.setCurrentIndex(index)
        scroll = tabs.currentWidget()
        assert isinstance(scroll, QScrollArea)
        for edit in editors:
            edit.setFocus()
            QApplication.processEvents()
            scroll.ensureWidgetVisible(edit, 0, 2)
            QApplication.processEvents()
            check_layout(lab, width, height, edit.viewport(), lab.run_button, back)
            assert edit.viewport().height() >= 2 * edit.fontMetrics().lineSpacing()
            assert (
                scroll.viewport()
                .rect()
                .contains(edit.viewport().mapTo(scroll.viewport(), edit.viewport().rect().center()))
            )
        assert scroll.horizontalScrollBar().maximum() == 0
    lab.inputs.tabs.setCurrentIndex(0)
    lab.progress.show()
    check_layout(lab, width, height, lab.progress, lab.run_button, back)
    lab.progress.hide()
    library = Library(lab, owner.project)
    library.show()
    library.query.setText("xtalk")
    check_layout(library, width, height, library.query, library.items, library.go)
    QTest.mouseClick(library.go, Qt.LeftButton)
    assert library.key == "xtalk"
    lab.install(recipe(library.key))
    lab.results.set_capture(run_lab(lab.validated(), lab.project))
    check_layout(lab, width, height, lab.results.scope, lab.results.legend, lab.sweep_button, back)
    show_readings(lab.results.split, height)
    lab.results.tabs.setCurrentWidget(lab.results.stats)
    check_layout(lab, width, height, lab.results.stats.viewport(), lab.exports)
    sweep = SweepDialog(lab, lab.validated())
    sweep.show()
    check_layout(sweep, width, height, sweep.values, sweep.run_button, sweep.output)
    sweep.cases = sweep.variable.vary(sweep.base, sweep.values.text())
    run_cases(sweep.cases, lab.project)
    assert len(sweep.cases) >= 2 and all(case.capture for case in sweep.cases)
    sweep.display()
    check_layout(sweep, width, height, sweep.scope, sweep.legend, sweep.detail, sweep.save, sweep.output)
    show_readings(sweep.split, height)
    check_layout(sweep, width, height, sweep.results.viewport(), sweep.detail, sweep.output)
    assert sweep.detail.isEnabled() and sweep.output.isEnabled()
    sweep.close()
    lab.close()


def test_component_list_scrolls_without_moving_log_or_actions(desktop):
    owner, width, height = desktop
    engines = EngineDialog(owner)
    engines.show()
    check_layout(engines, width, height, engines.core, engines.log, engines.importer, engines.exit)
    scroll = engines.findChild(QScrollArea)
    if height < 600:
        assert scroll and scroll.verticalScrollBar().maximum() > 0
    else:
        assert not scroll
    for key, (_, detail, _) in engines.rows.items():
        if scroll:
            scroll.ensureWidgetVisible(detail)
        check_layout(engines, width, height, detail, engines.log, engines.exit)
        QTest.mouseClick(detail, Qt.LeftButton)
        assert engines.log.toPlainText() == engines.record(key)
    engines.close()
