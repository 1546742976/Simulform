"""Open experiments from the desktop without treating an EasyEDA PCB as a lab."""

import json
import os
import subprocess
import sys
from pathlib import Path
from zipfile import ZipFile

import pytest
from PySide6.QtCore import QEventLoop, QMimeData, QPointF, Qt, QTimer, QUrl
from PySide6.QtGui import QDragEnterEvent, QDropEvent
from PySide6.QtWidgets import QFileDialog, QMessageBox

from simulform.board import DesignError
from simulform.signals.lab import TITLES, recipe
from simulform.ui import main
from simulform.ui.lab import SignalLab

EXAMPLES = Path(__file__).resolve().parents[1] / "examples/signals"
PCB = {"head": {"docType": 3}, "shape": ["TRACK~1~1~VCC~20 20 80 20~trace"]}


def save(path, data):
    path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8-sig")
    return path


def test_experiment_settings_follow_registered_models_and_old_circuit_format(tmp_path):
    for name in TITLES:
        data = recipe(name)
        path = save(tmp_path / "任意文件名.JSON", data)
        assert main.open_as_lab(path), name
        assert recipe(path) == json.loads(json.dumps(data))
    for path in EXAMPLES.glob("*.json"):
        assert main.open_as_lab(path), path
    assert not main.is_lab_file("experiment.json")
    folder = tmp_path / "工程.json"
    folder.mkdir()
    assert not main.open_as_lab(folder)


def test_dialog_and_drop_keep_unsaved_design(app, monkeypatch, tmp_path):
    w = main.Window(False)
    before = w.project
    w.dirty = True
    w.errors[0] = "已有工况"
    monkeypatch.setattr(QMessageBox, "question", lambda *args: pytest.fail("打开信号设置不应替换板图"))
    seen = []
    monkeypatch.setattr(SignalLab, "start", lambda lab: seen.append(lab.data()))
    monkeypatch.setattr(SignalLab, "exec", lambda lab: 0)
    path = save(tmp_path / "测试板.json", recipe("i2c"))
    monkeypatch.setattr(QFileDialog, "getOpenFileName", lambda *args: (str(path), ""))
    w.open_dialog()
    assert seen == [recipe("i2c")]

    source = EXAMPLES / "step.json"
    mime = QMimeData()
    mime.setUrls([QUrl.fromLocalFile(str(source))])
    pos = w.rect().center()
    with monkeypatch.context() as guard:
        guard.setattr(main, "open_as_lab", lambda p: pytest.fail("拖动预览时不应读取文件"))
        enter = QDragEnterEvent(pos, Qt.CopyAction, mime, Qt.LeftButton, Qt.NoModifier)
        w.dragEnterEvent(enter)
        assert enter.isAccepted()
    drop = QDropEvent(QPointF(pos), Qt.CopyAction, mime, Qt.LeftButton, Qt.NoModifier)
    w.dropEvent(drop)
    assert drop.isAccepted()
    assert len(seen) == 2 and seen[1]["type"] == "circuit"
    assert seen[1]["config"]["circuit"] == recipe(source)["config"]["circuit"]
    assert w.dirty and w.project is before and w.errors == {0: "已有工况"} and not w.reader
    w.dirty = False
    w.close()


def test_board_has_priority_even_with_experiment_name_and_fields(app, monkeypatch, tmp_path):
    w = main.Window(False)
    monkeypatch.setattr(w, "signals", lambda *args: pytest.fail("板图不能作为实验打开"))
    path = tmp_path / "experiment.json"
    model = recipe("tdr")
    for data in (PCB, {"dataStr": PCB}, {"dataStr": json.dumps(PCB)}):
        save(path, {**model, **data})
        assert not main.open_as_lab(path)
    save(path, {**model, "head": {"docType": 3}})
    assert not main.open_as_lab(path)
    save(path, PCB)
    w.dirty = True
    monkeypatch.setattr(w, "confirm_saved", lambda: False)
    original = w.project
    w.open_file(path)
    assert w.reader is None and w.project is original and w.dirty
    monkeypatch.setattr(w, "confirm_saved", lambda: True)
    loop = QEventLoop()
    timer = QTimer()
    timer.setSingleShot(True)
    timer.timeout.connect(loop.quit)
    w.imported.connect(loop.quit)
    timer.start(10000)
    w.open_file(path)
    loop.exec()
    assert w.project.board.source_format == "EasyEDA Std" and not w.dirty
    assert w.project.board.source == path.resolve() and len(w.project.board.traces) == 1
    current = w.project
    w.dirty = True
    damaged = save(tmp_path / "损坏.json", {**model, "head": {"docType": 3}})
    errors = []

    def warning(_owner, _title, text):
        errors.append(text)
        loop.quit()

    monkeypatch.setattr(QMessageBox, "warning", warning)
    timer.start(10000)
    w.open_file(damaged)
    loop.exec()
    assert errors and "PCB" in errors[0]
    assert w.project is current and w.dirty and not w.reader and w.editor.isEnabled()
    w.dirty = False
    w.close()


def test_no_extra_decode_of_board_or_oversize_input(monkeypatch, tmp_path):
    large = tmp_path / "large.json"
    with large.open("wb") as handle:
        handle.seek(main.EXPERIMENT_LIMIT)
        handle.write(b" ")
    board = save(tmp_path / "small.json", PCB)
    packed = tmp_path / "packed.json"
    with ZipFile(packed, "w") as archive:
        archive.writestr("board.json", json.dumps(PCB))
    monkeypatch.setattr(json, "loads", lambda *args: pytest.fail("板图应只由 PCB 导入器解析"))
    assert not main.open_as_lab(board)
    assert not main.open_as_lab(packed)
    monkeypatch.setattr(Path, "open", lambda *args: pytest.fail("大文件不应在界面线程读取"))
    assert not main.open_as_lab(large)


def test_bad_settings_leave_the_current_board_alone(app, monkeypatch, tmp_path):
    w = main.Window(False)
    before = w.project
    w.dirty = True
    warnings = []
    monkeypatch.setattr(QMessageBox, "warning", lambda _w, _title, text: warnings.append(text))
    monkeypatch.setattr(QMessageBox, "question", lambda *args: pytest.fail("无效 JSON 不应替换板图"))
    monkeypatch.setattr(w, "signals", lambda *args: pytest.fail("无效 JSON 不应启动求解"))
    path = tmp_path / "experiment.json"
    for data in (
        [],
        {"name": "i2c", "config": {}},
        {"axis": "time", "info": {"model": "i2c"}, "metrics": {}},
        {"type": "step", "config": {}},
        {"type": "unknown", "config": {}},
        {"type": ["tdr"], "config": {}},
        {"type": "tdr", "config": []},
        {"type": "tdr", "config": {"params": {"unknown": 1}}},
        {"type": "circuit", "config": {"name": "RC"}},
        {"circuit": "R1 x 0 10"},
    ):
        save(path, data)
        with pytest.raises(DesignError):
            main.open_as_lab(path)
        w.open_file(path)
        assert warnings.pop()
    for raw, expected in ((b'{"type":}', "JSON 格式错误"), (b"\xff", "UTF-8")):
        path.write_bytes(raw)
        w.open_file(path)
        assert expected in warnings.pop()
    assert not w.reader and w.project is before and w.dirty
    w.dirty = False
    w.close()


@pytest.mark.parametrize("case", ["tdr", "malformed", "damaged_board"])
def test_positional_smoke_finishes_without_modal_prompt(tmp_path, case):
    path = tmp_path / "实验设置.json"
    output = tmp_path / "预览.png"
    if case == "tdr":
        save(path, recipe(case))
    elif case == "malformed":
        path.write_bytes(b'{"type":')
    else:
        save(path, {"head": {"docType": 3}, **recipe("tdr")})
    run = subprocess.run(
        [sys.executable, "-B", "-m", "simulform", str(path), "--smoke", str(output)],
        env=dict(os.environ, QT_QPA_PLATFORM="offscreen", OPENBLAS_NUM_THREADS="1"),
        check=False,
        capture_output=True,
        timeout=30,
    )
    error = run.stderr.decode("utf-8", "replace")
    if case == "tdr":
        assert run.returncode == 0, error
        assert output.read_bytes().startswith(b"\x89PNG")
    else:
        assert run.returncode == 2 and "JSON" in error, error
        assert not output.exists()
