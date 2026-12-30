"""Edits in a focused spin box must reach the scenario before a shortcut acts."""

import json
import os
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest
from PySide6.QtCore import QProcess, Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QFileDialog, QMessageBox

from simulform.batch import solve_cases
from simulform.project import Project
from simulform.ui.main import Window
from simulform.ui.style import theme


@pytest.fixture
def window():
    app = QApplication.instance() or QApplication([])
    theme(app)
    w = Window(start_demo=False)
    w.show()
    w.activateWindow()
    app.processEvents()
    yield w
    if w.job:
        w.stopped = True
        w.finish(-1)
    w.dirty = False
    w.close()
    app.processEvents()


def type_without_enter(w, spin, text):
    w.editor.scroll.ensureWidgetVisible(spin)
    spin.setFocus()
    QApplication.processEvents()
    assert spin.hasFocus()
    QTest.keyClick(spin, Qt.Key_A, Qt.ControlModifier)
    QTest.keyClicks(spin, text)
    assert spin.hasFocus()


@pytest.mark.parametrize("key", [Qt.Key_F5, Qt.Key_F6])
def test_worker_receives_typed_load_before_editor_loses_focus(window, monkeypatch, key):
    captured = []

    def capture_start(self, program, args):
        captured.append(json.loads((Path(args[-1]) / "job.json").read_text("utf8")))

    monkeypatch.setattr(QProcess, "start", capture_start)
    index = window.project.index
    amps = window.editor.amps
    type_without_enter(window, amps, "0.333")
    QTest.keyClick(amps, key)
    assert len(captured) == 1
    request = captured[0]
    assert request["indices"] == ([index] if key == Qt.Key_F5 else [0, 1, 2])
    assert request["project"]["cases"][index]["loads"][0]["amps"] == 0.333


def test_ctrl_s_saves_focused_voltage(window, tmp_path):
    file = tmp_path / "新电压.sform"
    window.project.path = file
    volts = window.editor.volt
    type_without_enter(window, volts, "3.333")
    QTest.keyClick(volts, Qt.Key_S, Qt.ControlModifier)
    assert Project.load(file).case.source.volts == 3.333
    assert not window.dirty


def test_close_prompts_for_typed_load_without_enter(window, monkeypatch):
    questions = []

    def cancel(*args):
        questions.append(args[1])
        return QMessageBox.Cancel

    monkeypatch.setattr(QMessageBox, "question", cancel)
    type_without_enter(window, window.editor.amps, "0.333")
    assert not window.close()
    assert questions == ["保存工况"]
    assert window.project.case.loads[0].amps == 0.333


def test_duplicate_and_case_switch_preserve_each_load(window):
    editor = window.editor
    original = window.project.index
    type_without_enter(window, editor.amps, "0.333")
    editor.duplicate()
    duplicate = window.project.index
    type_without_enter(window, editor.amps, "0.444")
    editor.cases.setCurrentIndex(original)
    assert window.project.case.loads[0].amps == editor.amps.value() == 0.333
    editor.cases.setCurrentIndex(duplicate)
    assert window.project.case.loads[0].amps == editor.amps.value() == 0.444


def test_pending_load_invalidates_report_before_focus_change(window, monkeypatch):
    index = window.project.index
    assert not solve_cases(window.project, [index], lambda i, run: window.runs.update({i: run}))
    window.refresh()
    assert window.view.run is window.runs[index]
    type_without_enter(window, window.editor.amps, "0.333")
    assert window.view.run is None
    assert window.status.text() == "待重算"
    monkeypatch.setattr(QFileDialog, "getExistingDirectory", lambda *_: pytest.fail("stale report"))
    window.export()
    assert window.hint.text() == "请先运行要导出的工况"
