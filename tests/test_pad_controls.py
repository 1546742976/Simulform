"""Drive the real PCB canvas, quick search, inspector and background simulator."""

from threading import Event

import numpy as np
import pytest
from PySide6.QtCore import QEventLoop, QPointF, Qt, QTimer
from PySide6.QtTest import QTest

from simulform.board import DesignError
from simulform.project import Project
from simulform.signals import pad_transient
from simulform.signals.ngspice import find_engine
from simulform.signals.pad_setup import KEY, circuits
from simulform.signals.report import engineering
from simulform.ui.main import Window


@pytest.fixture
def window(app):
    w = Window(False)
    w.resize(1440, 850)
    w.show()
    w.activateWindow()
    app.processEvents()
    yield w
    w.ports.popup.hide()
    w.dirty = False
    w.close()


@pytest.fixture
def engine():
    try:
        return find_engine()
    except DesignError as exc:
        pytest.skip(str(exc))


def settled(w):
    dock = w.waves
    if dock.job or dock.queued:
        loop = QEventLoop()
        dock.updated.connect(loop.quit)
        QTimer.singleShot(10000, loop, loop.quit)
        loop.exec()
        dock.updated.disconnect(loop.quit)
    QTest.qWait(12)
    assert not dock.job and not dock.queued and not dock.pending_edit


def click(w, name, modifier=Qt.NoModifier, *, right=False):
    v = w.view
    pt = v.transform().map(QPointF(*w.project.board.pad(name).pos)).toPoint()
    assert v.rect().contains(pt)
    QTest.mouseClick(v, Qt.RightButton if right else Qt.LeftButton, modifier, pt)
    QTest.qWait(12)


def search(w, text):
    w.quick.begin(text)
    QTest.keyClick(w.quick, Qt.Key_Return)
    QTest.qWait(20)


def enter(e, name, text):
    value = e.fields[name]
    value.setFocus()
    value.selectAll()
    QTest.keyClicks(value, text)


def test_menu_source_and_ctrl_load_follow_edits_and_removal(window, engine):
    w, ctrl, z = window, window.ports, window.waves
    click(w, "U1.8", right=True)
    assert not ctrl.groups
    next(a for a in ctrl.popup.actions() if a.text().startswith("添加信号源")).trigger()
    ctrl.popup.hide()
    settled(w)
    e = ctrl.editor
    assert w.dirty and w.view.isVisible() and z.isVisible() and e.isVisible()
    unloaded = z.curve(1).values.max()
    click(w, "J4.4", Qt.ControlModifier)
    enter(e, "resistance_ohm", "220")
    settled(w)
    assert ctrl.active[1] == "load" and z.curve(2).values.max() < unloaded
    z.choose_channel(2, "负载电流")
    click(w, "U1.8")
    assert ctrl.active[1] == "source"
    enter(e, "frequency_hz", "250k")
    enter(e, "amplitude", "1.8")
    enter(e, "duty_pct", "35")
    QTest.keyClick(e.fields["duty_pct"], Qt.Key_Return)
    assert z.pending_edit
    settled(w)
    cap = z.readings[1].capture
    assert cap is z.readings[2].capture
    assert cap.x[-1] == pytest.approx(16e-6)
    assert z.curve(2).name == "负载电流"
    a, b = z.scope.cursors
    assert z.curve(2).at(a) == pytest.approx(1.8 / 270, rel=1e-3)
    assert abs(z.curve(2).at(b)) < 1e-7
    assert e.readouts["peak_a"].text() == engineering(cap.info["response"]["1.source"]["peak_a"], "A", 6)
    enter(e, "duty_pct", "105")
    assert not e.errors["duty_pct"].isHidden()
    settled(w)
    assert ctrl.groups["SDA"].drive.duty_pct == 35 and z.readings[1].capture is cap
    click(w, "J4.4", Qt.ShiftModifier)
    assert ctrl.active[0].name == "J4.4" and ctrl.groups["SDA"].count == 3
    assert len(ctrl.groups["SDA"].sources) == 2 and len(z.points) == 2
    assert e.parallel_warning.isVisible()
    e.remove_button.click()
    settled(w)
    assert ctrl.groups["SDA"].count == 2 and ctrl.groups["SDA"].source == "U1.8"
    click(w, "U1.8")
    e.remove_button.click()
    settled(w)
    assert len(z.points) == 2 and not z.scope.selected
    assert all("添加信号源" in r.reason for r in z.readings.values())


def test_multiple_sources_and_loads_switch_preserve_settings_and_returns(window, tmp_path):
    w, ctrl = window, window.ports
    click(w, "J1.1", Qt.ShiftModifier)
    e = ctrl.editor
    enter(e, "amplitude", "1.8")
    enter(e, "frequency_hz", "190k")
    assert ctrl.groups["+5V"].physical
    assert e.fields["return_pin"].currentText() == "自动 · J1.2"
    click(w, "J2.1", right=True)
    next(a for a in ctrl.popup.actions() if a.text().startswith("添加信号源")).trigger()
    ctrl.popup.hide()
    enter(e, "phase_deg", "45")
    enter(e, "frequency_hz", "220k")
    click(w, "J3.1", Qt.ControlModifier)
    enter(e, "resistance_ohm", "330")
    click(w, "C2.1", Qt.ControlModifier)
    enter(e, "resistance_ohm", "470")
    circuit = ctrl.groups["+5V"]
    assert circuit.count == 4
    assert [drive.frequency_hz for _, drive in circuit.sources] == [190e3, 220e3]
    assert [drive.amplitude for _, drive in circuit.sources] == [1.8, 3.3]
    assert [load.resistance_ohm for _, load in circuit.loads] == [330, 470]
    assert [p.name for p, _, _ in ctrl.ports()] == ["J1.1", "J2.1", "J3.1", "C2.1"]
    assert len(w.waves.points) == 4
    selector = e.fields["port"]
    assert selector.count() == 4
    selector.setCurrentIndex(0)
    assert e.item == circuit.drive and ctrl.active[0].name == "J1.1"
    selector.setCurrentIndex(1)
    assert e.item.phase_deg == 45 and e.fields["return_pin"].currentText() == "自动 · J2.2"
    e.fields["pick_return"].click()
    click(w, "C2.2")
    selector.setCurrentIndex(2)
    assert ctrl.active[1] == "load" and e.item.resistance_ohm == 330
    click(w, "C3.2", right=True)
    next(a for a in ctrl.popup.actions() if "回流焊盘" in a.text()).trigger()
    ctrl.popup.hide()
    updated = ctrl.groups["+5V"]
    assert updated.return_id("J3.1", "load") == "C3.2"
    assert updated.return_id("J2.1", "source") == "C2.2"
    assert updated.return_id("J1.1", "source") == ""
    assert w.waves.paired
    w.waves.toggle_paired()
    assert not w.waves.paired
    w.project.path = tmp_path / "同网并联.sform"
    assert w.save()
    w.waves.toggle_paired()
    w.install(Project.load(w.project.path))
    assert not w.waves.paired and not w.waves.vi_button.isChecked()
    assert not w.dirty and ctrl.groups["+5V"] == updated
    assert selector.currentData() == ("J3.1", "load")
    assert e.fields["return_pin"].currentData() == "C3.2"
    selector.setCurrentIndex(1)
    assert e.fields["return_pin"].currentData() == "C2.2"
    ctrl.remove(w.project.board.pad("J1.1"), "source")
    assert ctrl.groups["+5V"].drive.phase_deg == 45
    assert not w.waves.paired
    assert selector.count() == 3 and not e.parallel_warning.isVisible()
    assert e.fields["return_pin"].currentData() == "C2.2"


def test_return_pick_cancellation_wrong_net_search_and_mode_switch(window):
    w, ctrl = window, window.ports
    click(w, "J1.1", Qt.ShiftModifier)
    e = ctrl.editor
    pick, pin = e.fields["pick_return"], e.fields["return_pin"]
    pick.click()
    assert pick.isChecked() and w.view.port_mode == "return"
    assert w.view.highlight == "GND"
    click(w, "U1.8")
    assert w.view.port_mode == "return" and not ctrl.groups["+5V"].returns
    assert len(w.waves.points) == 1
    QTest.keyClick(w.view, Qt.Key_Escape)
    assert not pick.isChecked() and not w.view.port_mode and w.view.highlight == "+5V"
    pick.click()
    click(w, "J2.2")
    assert pin.currentData() == "J2.2" and not w.view.port_mode
    assert any(key == "回" and xy == w.project.board.pad("J2.2").pos for key, xy, *_ in w.view.port_markers)
    pin.lineEdit().setFocus()
    pin.lineEdit().selectAll()
    QTest.keyClicks(pin.lineEdit(), "j3.2")
    QTest.keyClick(pin.lineEdit(), Qt.Key_Return)
    assert ctrl.groups["+5V"].return_id("J1.1", "source") == "J3.2"
    e.fields["physical"].setCurrentIndex(1)
    assert not ctrl.groups["+5V"].physical and not e.field_available("pick_return")
    assert not any(key == "回" for key, *_ in w.view.port_markers)
    e.fields["physical"].setCurrentIndex(0)
    assert pin.currentData() == "J3.2"
    pin.setCurrentIndex(0)
    assert pin.currentText() == "自动 · J1.2" and not ctrl.groups["+5V"].returns
    click(w, "J2.1", Qt.ControlModifier)
    assert e.field_available("reference")
    pin.setCurrentIndex(pin.findData("C2.2"))
    ref = e.fields["reference"]
    ref.setCurrentIndex(ref.findData("SCL"))
    assert ctrl.groups["+5V"].reference == "SCL" and not ctrl.groups["+5V"].returns
    assert pin.findData("C2.2") == -1 and pin.findData("U1.7") > 0
    ref.setCurrentIndex(ref.findData(""))
    assert ctrl.groups["+5V"].physical and not pick.isEnabled()
    assert "回流网络" in e.notes.text()


def test_quick_find_placement_keyboard_and_layout(window):
    w, ctrl, z = window, window.ports, window.waves
    search(w, "添加负载")
    assert w.view.port_mode == "load"
    QTest.keyClick(w.view, Qt.Key_Escape)
    assert not w.view.port_mode and not ctrl.groups
    search(w, "添加信号源")
    assert w.view.port_mode == "source"
    click(w, "U1.8")
    assert not w.view.port_mode and z.points[1].name == "U1.8"
    search(w, "信号源频率")
    assert ctrl.editor.fields["frequency_hz"].hasFocus()
    w.resize(1180, 720)
    QTest.qWait(40)
    assert w.width() == 1180 and not z.table.isColumnHidden(4)
    assert w.view.width() > 360 and z.scope.width() > 360
    assert not ctrl.editor.scroll.horizontalScrollBar().maximum()
    search(w, "移除焊盘信号源")
    assert ctrl.editor.remove_button.hasFocus() and ctrl.groups["SDA"].drive
    QTest.keyClick(w.view, Qt.Key_4, Qt.ControlModifier)
    assert z.isHidden() and ctrl.editor.isHidden()
    assert not ctrl.active and ctrl.groups["SDA"].drive
    w.install(Project.create())
    assert not ctrl.groups and not z.points and not w.view.port_mode


def test_bundled_example_live_custom_cycle_save_reopen(window, engine, tmp_path):
    w, ctrl, z = window, window.ports, window.waves
    w.open_example("SF-01-pad-signals.sform")
    settled(w)
    assert not w.dirty and w.project.path is None
    assert ctrl.active[0].name == "U1.8"
    assert [z.curve(i).name for i in z.points] == ["设定电压", "端电压", "走线电流"]
    w.editor.cases.setCurrentIndex(2)
    settled(w)
    assert [z.curve(i).name for i in z.points] == ["设定电压", "端电压", "走线电流"]
    original = z.readings[1].capture
    assert original and all(r.capture is original for r in z.readings.values())
    e = ctrl.editor
    e.fields["shape"].setCurrentIndex(e.fields["shape"].findData("custom"))
    e.fields["points"].setPlainText("0 0\n20 0.9\n50 0.32\n80 1\n100 0")
    enter(e, "phase_deg", "30")
    settled(w)
    drive = ctrl.groups["SDA"].drive
    assert drive.shape == "custom" and drive.points[2] == (50.0, 0.32) and drive.phase_deg == 30
    assert all(
        r.capture is z.readings[1].capture and r.capture is not original for r in z.readings.values()
    )
    np.testing.assert_allclose(z.curve(1).values, drive.samples(z.curve(1).time))
    assert not np.allclose(z.curve(1).values, z.curve(2).values)
    z.toggle_point(3)
    click(w, "J4.4")
    z.choose_channel(2, "负载电流")
    p = w.project
    p.path = tmp_path / "保存焊盘与波形.sform"
    assert w.save() and not w.dirty
    saved = Project.load(p.path)
    assert circuits(saved) == ctrl.groups
    w.install(saved)
    settled(w)
    assert z.active == 2 and ctrl.active[1] == "load"
    assert z.hidden == {3} and z.curve(2).name == "负载电流"
    assert z.points[3].obj.net == "SDA" and len(z.scope.selected) == 2
    saved.analysis[KEY]["probes"][1]["key"] = "unknown"
    saved.analysis[KEY]["probes"][2]["xy"] = [10000.0, 10000.0]
    w.install(saved)
    settled(w)
    assert list(z.points) == [1] and ctrl.groups["SDA"].drive == drive


def test_old_worker_cannot_publish_after_multiple_edits(window, engine, monkeypatch):
    w, z = window, window.waves
    started, finish = Event(), Event()
    received = []
    z.updated.connect(lambda: received.append(z.readings[1]))
    solve = pad_transient.solve_encoded

    def delayed(deck, **opts):
        if not started.is_set():
            started.set()
            finish.wait(3)
            opts["cancel"] = None
        return solve(deck, **opts)

    monkeypatch.setattr(pad_transient, "solve_encoded", delayed)
    click(w, "U1.8", Qt.ShiftModifier)
    # Allow the first return-plane mesh to finish in the worker without
    # repeatedly taking back the GIL from the Qt event loop.
    waiting = QEventLoop()
    check = QTimer(waiting)
    check.timeout.connect(
        lambda: waiting.quit() if started.is_set() or not z.job and not z.queued else None
    )
    try:
        check.start(15)
        QTimer.singleShot(10000, waiting, waiting.quit)
        waiting.exec()
        check.stop()
        assert started.is_set()
        for value in ("210k", "370k", "400k"):
            w.ports.editor.fields["frequency_hz"].setText(value)
    finally:
        finish.set()
    settled(w)
    assert len(received) == 1
    assert received[0].capture.x[-1] == pytest.approx(10e-6)
    w.ports.editor.fields["frequency_hz"].setText("200k")
    z.remove(1)
    assert not z.pending_edit and not z.points
