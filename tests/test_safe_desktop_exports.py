"""Desktop saves must protect original data even when Qt returns an unsuffixed path."""

import json
from types import SimpleNamespace

import numpy as np
import pytest
from PySide6.QtCore import QEventLoop, QTimer
from PySide6.QtGui import QPixmap
from PySide6.QtWidgets import QFileDialog, QMessageBox

from simulform.board import DesignError
from simulform.importer import read_board
from simulform.project import Project
from simulform.signals.compare import read_trace
from simulform.signals.lab import recipe
from simulform.signals.touchstone import parse_network
from simulform.ui.exports import output_file, write_png
from simulform.ui.lab import SignalLab
from simulform.ui.main import Window
from simulform.ui.measure import Measurements


def save_to(monkeypatch, path):
    monkeypatch.setattr(QFileDialog, "getSaveFileName", lambda *args: (str(path), ""))


def run(dialog, action):
    loop = QEventLoop()
    timer = QTimer()
    timer.setSingleShot(True)
    timer.timeout.connect(loop.quit)
    results = []

    def done(success):
        results.append(success)
        loop.quit()

    dialog.completed.connect(done)
    timer.start(10000)
    action()
    if not results:
        loop.exec()
    timer.stop()
    dialog.completed.disconnect(done)
    assert results == [True], dialog.hint.toolTip()


def test_project_confirmed_name_and_normal_save(app, tmp_path, monkeypatch):
    window = Window(False)
    project = tmp_path / "板卡.sform"
    previous = Project.create()
    previous.analysis["experiments"] = [recipe("spi")]
    previous.save(project)
    original = project.read_bytes()
    notices = []
    monkeypatch.setattr(QMessageBox, "warning", lambda _, title, text: notices.append(text))
    save_to(monkeypatch, project.with_suffix(""))
    window.dirty = True
    assert not window.save(True)
    assert project.read_bytes() == original and project.name in notices[-1]
    assert window.dirty and window.project.path is None
    # A full name returned by Qt has already been confirmed by the user.
    save_to(monkeypatch, project)
    assert window.save(True)
    assert not Project.load(project).analysis
    window.project.analysis["experiments"] = [recipe("tdr")]
    assert window.save()
    assert Project.load(project).analysis["experiments"][0]["type"] == "tdr"
    save_to(monkeypatch, tmp_path / "新工程")
    assert window.save(True) and (tmp_path / "新工程.sform").exists()


def test_png_save_preserves_previous_image_on_failure(app, tmp_path, monkeypatch):
    window = Window(False)
    path = tmp_path / "板图.png"
    save_to(monkeypatch, path)
    window.image()
    original = path.read_bytes()
    assert original.startswith(b"\x89PNG")
    with pytest.raises(DesignError):
        write_png(path, QPixmap())
    assert path.read_bytes() == original
    lab = SignalLab(window, "tdr", False)
    run(lab, lab.start)
    save_to(monkeypatch, path.with_suffix(""))
    lab.image()
    assert lab.status.text() == "保存失败" and path.read_bytes() == original
    trace = tmp_path / "波形.png"
    save_to(monkeypatch, trace)
    lab.image()
    assert trace.read_bytes().startswith(b"\x89PNG")


def test_alias_of_input_is_never_a_destination(tmp_path):
    board = tmp_path / "original.json"
    board.write_bytes(b"synthetic")
    directory = tmp_path / "exports"
    directory.mkdir()
    alias = directory / ".." / board.name
    assert alias != board and alias.samefile(board)
    with pytest.raises(DesignError, match="original.json"):
        output_file(alias, ".json", sources=(board,))


@pytest.mark.parametrize("route", ["startup", "import", "attach", "project"])
def test_network_input_survives_deembedding(app, tmp_path, monkeypatch, route):
    source = tmp_path / "网络.s2p"
    source.write_text(
        "! Keep the measured file\n# GHz S MA R 50\n"
        + "".join(f"{i} .1 0 .7 {-36 * i} .3 0 .2 0\n" for i in range(4)),
        encoding="utf8",
    )
    window = Window(False)
    if route == "project":
        project = tmp_path / "实验.sform"
        window.project.analysis["experiments"] = [recipe(source)]
        window.project.save(project)
        assert tmp_path.name not in project.read_text("utf8")
        window.install(Project.load(project))
    lab = SignalLab(window, source if route == "startup" else "touchstone", False)
    if route == "import":
        run(lab, lambda: lab.load_path(source))
    elif route == "attach":
        monkeypatch.setattr(QFileDialog, "getOpenFileName", lambda *args: (str(source), ""))
        lab.inputs.load_file()
    elif route == "project":
        run(lab, lambda: lab.reopen(0))
    if route != "project":
        # The measurement instrument can update the same source after import.
        source.write_bytes(source.read_bytes() + b"! new comment\n")
    original = source.read_bytes()
    lab.inputs.values["delay_in"].setText("50ps")
    run(lab, lab.start)
    assert lab.network_action.isEnabled()
    for selection in (source, source.with_suffix("")):
        save_to(monkeypatch, selection)
        lab.network_save()
        assert lab.status.text() == "导出失败"
        assert source.read_bytes() == original
    output = tmp_path / "新网络.s2p"
    save_to(monkeypatch, output.with_suffix(""))
    lab.network_save()
    net = parse_network(output.read_bytes(), output.name)
    assert np.angle(net.s[1, 1, 0], deg=True) == pytest.approx(-18.0)
    assert source.read_bytes() == original


def test_measurements_protect_templates_and_drop_stale_rows(app, tmp_path, monkeypatch):
    run_meta = dict(condition="Test", source_a=0.9, copper_w=0.02, heat=None, loads=[], probes=[])
    dialog = Measurements(None, [SimpleNamespace(meta=run_meta)])
    source = tmp_path / "measurements.csv"
    original = b"case,metric,point,value,unit,split\nTest,current,source,0.98,A,test\n"
    source.write_bytes(original)
    dialog.show_file(source)
    assert dialog.out.isEnabled() and dialog.raw.rowCount() == dialog.score.rowCount() == 1
    save_to(monkeypatch, source)
    dialog.example()
    assert source.read_bytes() == original and "未导出" in dialog.state.text()
    save_to(monkeypatch, tmp_path / "template.csv")
    dialog.example()
    assert "source,,A" in (tmp_path / "template.csv").read_text("utf-8-sig")
    monkeypatch.setattr(QFileDialog, "getExistingDirectory", lambda *args: str(tmp_path))
    dialog.save()
    assert len(list(tmp_path.glob("measure-*/summary.csv"))) == 1
    bad = tmp_path / "invalid.csv"
    bad.write_bytes(b"a,b\n1,2\n")
    monkeypatch.setattr(QFileDialog, "getOpenFileName", lambda *args: (str(bad), ""))
    monkeypatch.setattr(QMessageBox, "warning", lambda *args: None)
    dialog.read()
    assert not dialog.out.isEnabled() and not dialog.data and not dialog.summary
    assert dialog.raw.rowCount() == dialog.score.rowCount() == 0
    assert bad.name in dialog.state.text()
    dialog.save()
    assert len(list(tmp_path.glob("measure-*/summary.csv"))) == 1
    assert source.read_bytes() == original


def test_board_and_reference_are_separate_from_experiment_outputs(app, tmp_path, monkeypatch):
    board = tmp_path / "design.json"
    design = {"head": {"docType": 3}, "shape": ["TRACK~1~1~VCC~20 20 80 20~trace"]}
    board.write_text(json.dumps(design), encoding="utf8")
    window = Window(False)
    window.install(Project.create(read_board(board)))
    lab = SignalLab(window, "tdr", False)
    save_to(monkeypatch, board)
    lab.save_config()
    assert lab.status.text() == "保存失败" and json.loads(board.read_text("utf8")) == design
    config = tmp_path / "my.json"
    save_to(monkeypatch, config)
    lab.save_config()
    lab.name.setText("重新保存")
    lab.save_config()
    assert recipe(config)["config"]["name"] == "重新保存"
    existing = tmp_path / "Simulform-signals"
    existing.mkdir()
    csv = existing / "waveforms.csv"
    original = b"time_ns,V\n0,0\n0.1,.04\n1,.8\n10,3\n"
    csv.write_bytes(original)
    run(lab, lab.start)
    channel = next(k for k, unit in lab.results.scope.capture.units.items() if unit == "V")
    lab.reference = dict(read_trace(csv), channel=channel, probe="test")
    run(lab, lab.start)
    monkeypatch.setattr(QFileDialog, "getExistingDirectory", lambda *args: str(tmp_path))
    lab.export()
    assert csv.read_bytes() == original
    assert (tmp_path / "Simulform-signals-2" / "comparison.csv").is_file()
