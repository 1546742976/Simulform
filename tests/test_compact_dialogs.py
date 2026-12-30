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


@pytest.mark.parametrize("width,height", [(853, 440), (911, 512), (1536, 838)])
def test_board_measurement_and_route_dialogs_keep_actions_visible(monkeypatch, width, height):
    from PySide6.QtWidgets import QDialog, QScrollArea, QWidget

    from simulform.project import Project
    from simulform.ui.measure import Measurements
    from simulform.ui.pairroutes import PairRoutes
    from simulform.ui.pickcircuit import RouteDialog, SelectionDialog
    from simulform.ui.trace import TraceDialog

    app = QApplication.instance() or QApplication([])
    theme(app)
    screen = SimpleNamespace(availableGeometry=lambda: QRect(0, 0, width, height))
    monkeypatch.setattr(QDialog, "screen", lambda self: screen)
    owner = QWidget()
    owner.resize(width - 40, height - 40)
    owner.project = Project.create()
    owner.routes = {}
    capture = SimpleNamespace(units={"V(OUT)": "V"})
    for dialog, action in (
        (Measurements(owner, []), "关闭"),
        (SelectionDialog(owner), "载入电路"),
        (RouteDialog(owner, {"SDA": "数据 SDA"}), "应用并运行"),
        (PairRoutes(owner, {"P": "激励线", "N": "受扰线"}), "应用并运行"),
        (TraceDialog(owner, capture, None), "应用对照"),
    ):
        dialog.show()
        app.processEvents()
        if isinstance(dialog, TraceDialog):
            dialog.apply()
            app.processEvents()
            assert dialog.error.isVisible()
        assert dialog.width() <= width - 30
        assert dialog.height() <= height - 36
        btn = next(b for b in dialog.findChildren(QPushButton) if b.text() == action)
        assert btn.isVisible()
        for scroll in dialog.findChildren(QScrollArea):
            assert not scroll.isAncestorOf(btn)
            scroll.verticalScrollBar().setValue(scroll.verticalScrollBar().maximum())
        assert dialog.rect().contains(btn.mapTo(dialog, btn.rect().bottomRight()))
        dialog.reject()
    owner.close()
