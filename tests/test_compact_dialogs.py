"""A 720p screen at 150% scaling has only 480 logical rows before the taskbar."""

import os
from types import SimpleNamespace

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest
from PySide6.QtCore import QPoint, QRect
from PySide6.QtWidgets import QApplication, QPushButton

from simulform.ui.dialogs import Options, Pins
from simulform.ui.main import Window
from simulform.ui.style import theme


@pytest.mark.parametrize("width,height", [(853, 440), (853, 480), (911, 512), (1024, 576)])
def test_compact_board_window_and_dialog_footers_fit(monkeypatch, width, height):
    app = QApplication.instance() or QApplication([])
    theme(app)
    screen = SimpleNamespace(availableGeometry=lambda: QRect(0, 0, width, height))
    for cls in (Window, Options, Pins):
        monkeypatch.setattr(cls, "screen", lambda self: screen)
    window = Window(start_demo=False)
    window.show()
    app.processEvents()
    try:
        # Leave room for a native title bar and window borders.
        assert window.height() <= height - 36
        run = window.editor.run
        assert window.rect().contains(run.mapTo(window, run.rect().bottomRight()))
        canvas_bottom = window.view.mapTo(window, window.view.rect().bottomRight()).y()
        assert canvas_bottom < window.result.mapTo(window, QPoint()).y()
        view = window.view
        view.fit()
        # Keep the board legible without placing copper under the colour bar.
        from simulform.ui.canvas import rect

        shown = view.transform().mapRect(rect(window.project.board.outline))
        assert shown.height() > 0.6 * view.height()
        assert shown.top() >= 9 and shown.bottom() <= view.height() - 35
        table = window.result.compare
        assert table.viewport().height() >= 2 * table.rowHeight(0)
        board, case = window.project.board, window.project.case
        for dialog in (Pins(window, board, case.source.positive, "电源"), Options(window, board, case)):
            dialog.show()
            app.processEvents()
            ok = next(b for b in dialog.findChildren(QPushButton) if b.objectName() == "primary")
            assert dialog.height() <= height - 36
            assert ok.isVisible() and ok.isEnabled()
            assert dialog.rect().contains(ok.mapTo(dialog, ok.rect().bottomRight()))
            dialog.reject()
    finally:
        window.close()
