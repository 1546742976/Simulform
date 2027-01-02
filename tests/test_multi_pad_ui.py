"""Exercise multi-port edits from the canvas and Ctrl+P through the actual plotted traces."""

from threading import Event

import numpy as np
import pytest
import test_pad_controls as pads
from PySide6.QtCore import QEventLoop, Qt, QTimer
from PySide6.QtTest import QTest

from simulform.project import Project
from simulform.signals import pad_transient
from simulform.signals.pad_setup import KEY

window, engine = pads.window, pads.engine
pytestmark = pytest.mark.usefixtures("engine")


def quick(w, title, *, blocked=False):
    QTest.keyClick(w.view, Qt.Key_P, Qt.ControlModifier)
    assert w.quick.popup.isVisible() and w.quick.hasFocus()
    w.quick.setText(title)
    hit = w.quick.matches[w.quick.items.currentRow()]
    assert hit.title == title and bool(hit.blocked) == blocked
    QTest.keyClick(w.quick, Qt.Key_Return)
    QTest.qWait(12)
    assert w.quick.popup.isVisible() == blocked


def plotted(panel, pin):
    scope = panel.scope
    result = {}
    for trace in scope.selected:
        if pin in trace.split():
            values, unit = scope.curves[trace]
            result[unit] = values
    return result


def set_dc(editor, level):
    shape = editor.fields["shape"]
    shape.setCurrentIndex(shape.findData("dc"))
    pads.enter(editor, "amplitude", level)
    pads.enter(editor, "resistance_ohm", "0.5")


def test_second_shift_driver_pairs_actual_currents_and_ctrl_loads(window, tmp_path):
    w, z = window, window.waves
    pads.click(w, "J1.1", Qt.ShiftModifier)
    e = w.ports.editor
    set_dc(e, "5")
    pads.click(w, "J3.1", Qt.ControlModifier)
    pads.enter(e, "resistance_ohm", "100")
    pads.settled(w)
    assert not z.vi_button.isChecked() and set(plotted(z, "J3.1")) == {"V"}

    pads.click(w, "J2.1", Qt.ShiftModifier)
    assert z.vi_button.isChecked()
    set_dc(e, "3.3")
    pads.click(w, "C2.1", Qt.ControlModifier)
    pads.enter(e, "resistance_ohm", "70")
    pads.settled(w)
    assert w.ports.groups["+5V"].physical
    a, b, load, other = (plotted(z, pin) for pin in ("J1.1", "J2.1", "J3.1", "C2.1"))
    assert a["A"].min() > 0 and b["A"].max() < 0
    np.testing.assert_allclose(a["A"] + b["A"], load["A"] + other["A"], atol=1e-7)
    np.testing.assert_allclose(load["V"], load["A"] * 100)
    np.testing.assert_allclose(other["V"], other["A"] * 70)
    np.testing.assert_allclose(a["V"], 5 - 0.5 * a["A"])
    np.testing.assert_allclose(b["V"], 3.3 - 0.5 * b["A"])

    QTest.mouseClick(z.vi_button, Qt.LeftButton)
    assert not z.paired and all(set(plotted(z, p.name)) == {"V"} for p in z.points.values())
    quick(w, "同时显示电压和电流")
    assert z.vi_button.isChecked()
    w.project.path = tmp_path / "paired.sform"
    assert w.save()
    saved = Project.load(w.project.path)
    assert saved.analysis[KEY]["paired"] and saved.analysis[KEY]["paired_override"]
    QTest.mouseClick(z.vi_button, Qt.LeftButton)
    w.install(saved)
    pads.settled(w)
    assert z.vi_button.isChecked()
    np.testing.assert_allclose(plotted(z, "J2.1")["A"], b["A"])


def test_multi_source_example_live_edits_reach_both_loads(window):
    w, z = window, window.waves
    quick(w, "多源回流示例")
    pads.settled(w)
    assert not w.dirty and w.ports.active[0].name == "J2.1"
    sources = dict(w.ports.groups["+5V"].sources)
    for pin, amplitude in (("J1.1", "0.25"), ("J2.1", "0.15")):
        before = z.readings[1].capture
        loads = {name: plotted(z, name) for name in ("J3.1", "C1.1")}
        quick(w, f"{pin} · 信号源")
        assert w.ports.active == (w.project.board.pad(pin), "source")
        pads.enter(w.ports.editor, "amplitude", amplitude)
        pads.settled(w)
        now = z.readings[1].capture
        assert now and now is not before and all(rd.capture is now for rd in z.readings.values())
        for name, previous in loads.items():
            current = plotted(z, name)
            for unit in ("V", "A"):
                assert current[unit].max() < previous[unit].max()
        updated = dict(w.ports.groups["+5V"].sources)
        assert updated[pin].amplitude == float(amplitude)
        assert all(updated[key] == source for key, source in sources.items() if key != pin)
        sources = updated

    quick(w, "C1.1 · 负载")
    before = plotted(z, "C1.1")["A"].max()
    pads.enter(w.ports.editor, "resistance_ohm", "40")
    pads.settled(w)
    load = plotted(z, "C1.1")
    assert 0 < load["A"].max() < before
    np.testing.assert_allclose(load["V"], 40 * load["A"])
    assert dict(w.ports.groups["+5V"].sources) == sources
    assert w.ports.groups["+5V"].item("J3.1", "load").resistance_ohm == 10


def test_quick_remove_last_driver_invalidates_traces_and_replacing_recovers(window):
    w, z = window, window.waves
    quick(w, "多源回流示例")
    pads.settled(w)
    loads = w.ports.groups["+5V"].loads
    for pin in ("J2.1", "J1.1"):
        quick(w, f"{pin} · 信号源")
        quick(w, "移除焊盘信号源")
        button = w.ports.editor.remove_button
        assert button.hasFocus() and w.ports.groups["+5V"].item(pin, "source")
        QTest.mouseClick(button, Qt.LeftButton)
        pads.settled(w)
        assert not w.ports.groups["+5V"].item(pin, "source")
        if pin == "J2.1":
            assert z.readings[2].selected("源电流") is None
            assert plotted(z, "J3.1")["A"].max() > 0

    assert not z.scope.selected and len(z.readings) == 5
    assert all(not rd.capture and "添加信号源" in rd.reason for rd in z.readings.values())
    quick(w, "移除焊盘信号源", blocked=True)
    assert not any(hit.title.endswith("· 信号源") for hit in w.quick.entries)
    QTest.keyClick(w.quick, Qt.Key_Escape)
    quick(w, "添加信号源")
    assert w.view.port_mode == "source"
    w.view.fit()
    pads.click(w, "J2.1")
    pads.settled(w)
    assert w.ports.groups["+5V"].loads == loads
    assert z.readings[2].selected("源电流") and plotted(z, "J3.1")["A"].max() > 0
    quick(w, "J2.1 · 信号源")
    assert w.ports.active == (w.project.board.pad("J2.1"), "source")


def test_local_return_action_adds_a_scaled_track_and_preserves_the_driver(window):
    w, z = window, window.waves
    quick(w, "多源回流示例")
    pads.settled(w)
    driver = w.ports.active
    z.remove(5)
    pads.settled(w)
    QTest.mouseClick(z.vi_button, Qt.LeftButton)
    quick(w, "测量回流焊盘")
    pads.settled(w)
    assert w.ports.active == driver and z.paired and z.active == 5
    assert z.points[5].name == "J2.2" and len(z.scope.selected) == 10
    tracks = z.scope.plot_groups()
    assert len(tracks["return"]) == 1 and len(tracks["V"]) == 4 and len(tracks["A"]) == 5
    assert "J2.2" in tracks["return"][0]
    negative = plotted(z, "J2.2")
    np.testing.assert_allclose(negative["V"], z.readings[2].selected("回流压降").values)
    assert np.ptp(negative["V"]) > 1e-4
    button = w.ports.editor.fields["measure_return"]
    QTest.mouseClick(button, Qt.LeftButton)
    assert len(z.points) == 5 and not (z.queued or z.job)
    z.toggle_tracks()
    assert len(z.scope.plot_groups()) == 10
    z.toggle_tracks()
    z.toggle_point(5)
    assert "return" not in z.scope.plot_groups()
    QTest.mouseClick(button, Qt.LeftButton)
    assert 5 not in z.hidden and "return" in z.scope.plot_groups()
    for pin in ("J2.1", "J1.1"):
        w.ports.remove(w.project.board.pad(pin), "source")
    pads.settled(w)
    assert not z.scope.selected and "添加信号源" in z.readings[5].reason


def test_paired_difference_menu_can_follow_either_quantity_without_switching_channels(window):
    w, z = window, window.waves
    quick(w, "多源回流示例")
    pads.settled(w)
    assert z.active == 2 and z.paired
    for label, channel, tag in (("电流差", "源电流", "ΔI"), ("电压差", "端电压", "ΔU")):
        z.difference_menu()
        menu = next(action.menu() for action in z.difference_popup.actions() if action.text() == label)
        option = next(action for action in menu.actions() if "P2 − P1" in action.text())
        option.trigger()
        z.difference_popup.hide()
        assert z.delta.name.startswith(tag) and len(z.scope.plot_groups()) == 4
        assert z.curve(1).name == z.curve(2).name == "端电压"
        assert len(z.scope.selected) == 11
        expected = z.readings[2].selected(channel).values - z.readings[1].selected(channel).values
        np.testing.assert_allclose(z.delta.values, expected)
    z.choose_difference()
    assert not z.delta and len(z.scope.selected) == 10


def test_shared_positive_pad_pairs_voltage_and_current_by_selected_role(window):
    w, z = window, window.waves
    quick(w, "多源回流示例")
    pads.settled(w)
    pads.click(w, "J1.1", Qt.ControlModifier)
    w.ports.change_return("J3.2")
    pads.settled(w)
    assert z.curve(1).name == "负载电流"
    assert z.complement(1, z.curve(1)).name == "负载端电压"
    w.ports.close_editor()
    z.draw()
    assert z.complement(1, z.curve(1)).name == "负载端电压"
    quick(w, "J1.1 · 信号源")
    assert z.curve(1).name == "源电流" and z.complement(1, z.curve(1)).name == "端电压"


def test_edits_during_first_mesh_reuse_the_copper_and_only_run_latest_deck(window, monkeypatch):
    w, z = window, window.waves
    started, release = Event(), Event()
    build, solve = pad_transient.build_return, pad_transient.solve_encoded
    meshes, decks = [], []

    def delayed(*args, **kwargs):
        meshes.append(1)
        started.set()
        release.wait(5)
        return build(*args, **kwargs)

    def observe(*args, **kwargs):
        decks.append(1)
        return solve(*args, **kwargs)

    monkeypatch.setattr(pad_transient, "build_return", delayed)
    monkeypatch.setattr(pad_transient, "solve_encoded", observe)
    quick(w, "多源回流示例")
    wait = QEventLoop()
    poll = QTimer(wait)
    poll.timeout.connect(lambda: wait.quit() if started.is_set() else None)
    try:
        poll.start(15)
        QTimer.singleShot(4000, wait, wait.quit)
        wait.exec()
        poll.stop()
        assert started.is_set()
        for frequency in ("55k", "60k", "80k"):
            w.ports.editor.fields["frequency_hz"].setText(frequency)
    finally:
        release.set()
    pads.settled(w)
    assert len(meshes) == len(decks) == 1
    assert z.readings[3].capture.x[-1] == pytest.approx(50e-6)
