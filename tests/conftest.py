"""Provide one styled desktop and discard closed test windows between GUI tests."""

import os

import pytest


@pytest.fixture(scope="session")
def qt_desktop():
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtWidgets import QApplication

    from simulform.ui.style import theme

    desktop = QApplication.instance() or QApplication([])
    theme(desktop)
    return desktop


@pytest.fixture
def app(qt_desktop):
    from PySide6.QtCore import QEvent, Qt

    before = set(qt_desktop.topLevelWidgets())
    yield qt_desktop
    # A closed QMainWindow can still own Python signal handlers, its canvas,
    # and the mesh for every case. Only remove roots closed by this test.
    for window in qt_desktop.topLevelWidgets():
        if (
            window not in before
            and window.parentWidget() is None
            and not window.isVisible()
            and window.windowType() in (Qt.Window, Qt.Dialog)
        ):
            window.deleteLater()
    qt_desktop.sendPostedEvents(None, QEvent.DeferredDelete)
