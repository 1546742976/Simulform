"""The compact lab toolbar keeps commands reachable through its file menu."""

from PySide6.QtCore import Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QFileDialog

from simulform.ui.lab import SignalLab
from simulform.ui.main import Window


def test_lab_file_menu_survives_resize_and_keeps_busy_state(app, monkeypatch):
    owner = Window(False)
    lab = SignalLab(owner, autorun=False)
    lab.show()
    prompts = []

    def cancel(parent, title, *_args):
        prompts.append((parent, title))
        return "", ""

    monkeypatch.setattr(QFileDialog, "getOpenFileName", cancel)
    for width in (760, 1280, 760):
        lab.resize(width, 550)
        app.processEvents()
        assert lab.width() == width and lab.minimumSizeHint().width() <= width
        for button in (lab.finder, lab.board, lab.saved, lab.exports, lab.sweep_button, lab.run_button):
            assert button.isVisible() and button.text()
            assert lab.rect().contains(button.mapTo(lab, button.rect().bottomRight()))
        lab.stored_menu()
        actions = lab.history.actions()
        assert lab.examples.isVisible() == lab.bring.isVisible() == (width == 1280)
        assert any(a.menu() is lab.menu for a in actions) == (width == 760)
        if width == 760:
            assert "Ctrl+O" in actions[0].text() and lab.menu.actions()
            actions[0].trigger()
        else:
            lab.bring.click()
        assert any("Ctrl+S" in a.text() for a in actions)
    assert len(prompts) == 3 and all(parent is lab and "导入" in title for parent, title in prompts)
    for busy in (True, False):
        lab.busy(busy)
        assert lab.run_button.isEnabled()
        assert all(
            button.isEnabled() != busy
            for button in (
                lab.finder,
                lab.bring,
                lab.examples,
                lab.saved,
                lab.board,
                lab.exports,
                lab.sweep_button,
            )
        )
    QTest.keyClick(lab, Qt.Key_1, Qt.ControlModifier)
    assert lab.sidebar.isHidden() and lab.focus.text() == "显示参数"
    lab.focus.click()
    assert not lab.sidebar.isHidden() and lab.focus.text() == "收起参数"
    lab.close()
    owner.close()
