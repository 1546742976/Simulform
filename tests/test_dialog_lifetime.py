"""Dialogs opened by desktop actions must not hold old designs or result arrays."""

import gc
import weakref

import pytest
from PySide6.QtCore import QCoreApplication, QEvent, QTimer
from PySide6.QtWidgets import QApplication, QDialog, QMessageBox

from simulform.batch import solve_cases
from simulform.project import Project
from simulform.ui.dialogs import Options, Pins
from simulform.ui.lab import SignalLab
from simulform.ui.main import Window
from simulform.ui.measure import Measurements


def flush_deletes():
    QApplication.processEvents()
    QCoreApplication.sendPostedEvents(None, QEvent.DeferredDelete)
    QApplication.processEvents()


@pytest.fixture
def desktop(app):
    window = Window(start_demo=False)
    window.show()
    app.processEvents()
    yield window
    window.dirty = False
    window.close()
    window.deleteLater()
    flush_deletes()


def open_and_close(action, expected, *, accept=False, edit=None):
    opened = []
    destroyed = []

    def finish():
        dialog = QApplication.activeModalWidget()
        opened.append(type(dialog))
        if not isinstance(dialog, QDialog):
            return
        dialog.destroyed.connect(lambda *_: destroyed.append(True))
        try:
            if edit and type(dialog) is expected:
                edit(dialog)
            if accept:
                dialog.accept()
        finally:
            if dialog.isVisible():
                dialog.reject()

    QTimer.singleShot(0, finish)
    action()
    flush_deletes()
    assert opened == [expected]
    assert destroyed == [True]


def test_project_switch_releases_old_board_and_results(desktop):
    window = desktop
    index = window.project.index
    assert not solve_cases(window.project, [index], lambda i, result: window.runs.update({i: result}))
    window.refresh()
    board = weakref.ref(window.project.board)
    run = weakref.ref(window.runs[index])
    xy = weakref.ref(window.runs[index].fields["xy"])
    editor = window.editor
    pick = editor.pin_widgets["load", "positive"][0]
    for _ in range(2):
        open_and_close(window.measurements, Measurements, accept=True)
        open_and_close(window.nav.diagnostics_button.click, QDialog, accept=True)
        open_and_close(editor.details.click, Options)
        open_and_close(pick.click, Pins)

    def change_temperature(dialog):
        dialog.inputs["temperature_c"].setText("31")

    open_and_close(editor.details.click, Options, accept=True, edit=change_temperature)
    assert window.project.case.settings.temperature_c == 31
    open_and_close(pick.click, Pins, accept=True, edit=lambda dialog: dialog.clear())
    assert not window.project.case.loads[0].positive
    window.install(Project.create())
    flush_deletes()
    gc.collect()
    assert board() is None and run() is None and xy() is None


def test_error_details_do_not_accumulate_in_open_lab(desktop):
    lab = SignalLab(desktop, "i2c", autorun=False)
    lab.show()
    try:
        lab.name.clear()
        lab.run_button.click()
        assert lab.details.isVisible()
        for _ in range(3):
            open_and_close(lab.details.click, QMessageBox, accept=True)
    finally:
        lab.changed = False
        lab.close()
        lab.deleteLater()
        flush_deletes()
