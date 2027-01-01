"""Exercise the actual split workspace, including the cross-window handoff."""

from dataclasses import replace
from pathlib import Path

import numpy as np
import pytest
from PySide6.QtCore import QEventLoop, QPoint, QPointF, Qt, QTimer
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QFileDialog
from shapely import LineString

from simulform.batch import solve_cases
from simulform.board import DesignError
from simulform.project import Project
from simulform.signals.ngspice import find_engine
from simulform.signals.pointwaves import Curve, Session, Spot, subtract
from simulform.signals.report import engineering
from simulform.signals.route import route_options
from simulform.ui.lab import SignalLab
from simulform.ui.main import Window


@pytest.fixture
def home(app):
    w = Window(False)
    w.show()
    w.resize(1366, 768)
    w.activateWindow()
    app.processEvents()
    yield w
    w.dirty = False
    w.close()


def _wait(w):
    dock = w.waves
    if dock.job or dock.queued:
        loop = QEventLoop()
        dock.updated.connect(loop.quit)
        QTimer.singleShot(15000, loop, loop.quit)
        loop.exec()
        dock.updated.disconnect(loop.quit)
    QTest.qWait(12)
    assert not dock.job and not dock.queued


def _click(w, xy):
    pt = w.view.transform().map(QPointF(*xy)).toPoint()
    QTest.mouseClick(w.view, Qt.LeftButton, pos=pt)
    QTest.qWait(10)


def _pin(w, key):
    _click(w, w.project.board.pad(key).pos)


def _wire(w, name, offset):
    trace = next(t for t in w.project.board.traces if t.net == name)
    _click(w, LineString(trace.points).interpolate(offset, normalized=True).coords[0])


def test_two_positions_power_step_voltage_difference_and_case_change(home, app, tmp_path, monkeypatch):
    w, dock = home, home.waves
    assert not solve_cases(w.project, [1], lambda i, r: w.runs.update({i: r}))
    w.refresh()
    _pin(w, "J2.1")
    _pin(w, "J3.1")
    _wait(w)
    assert dock.isVisible() and w.view.isVisible() and w.bar.waves.isChecked()
    assert len(w.view.wave_markers) == len(dock.scope.selected) == 2
    assert [s.name for s in dock.points.values()] == ["J2.1", "J3.1"]
    dock.compare.click()
    dock.difference_popup.actions()[1].trigger()
    dock.difference_popup.hide()
    app.processEvents()
    assert dock.pair == (1, 2)
    assert dock.delta.values[-1] == pytest.approx(0.00303849, abs=1e-8)
    assert len(dock.scope.plot_groups()) == 2
    assert "P1−P2" in dock.times.text()
    w.resize(770, 730)
    QTest.qWait(35)
    assert w.deck.orientation() == Qt.Vertical
    assert dock.scroll.verticalScrollBar().maximum() == 0
    assert dock.table.verticalScrollBar().maximum() == 0
    image = tmp_path / "联动.png"
    monkeypatch.setattr(QFileDialog, "getSaveFileName", lambda *args: (str(image), ""))
    dock.export()
    assert image.read_bytes().startswith(b"\x89PNG")
    w.editor.cases.setCurrentIndex(2)
    assert not dock.readings and not dock.scope.capture
    _wait(w)
    assert all("F5" in r.reason for r in dock.readings.values())
    assert not dock.scope.capture and not dock.pair
    w.editor.cases.setCurrentIndex(1)
    _wait(w)
    assert len(dock.scope.selected) == 2
    w.editor.amps.setValue(0.43)
    assert not dock.scope.capture


def test_trace_positions_have_distinct_delay_and_a_shared_time_reference(home, app):
    w, dock = home, home.waves
    _wire(w, "SENSE", 0.25)
    _wire(w, "SENSE", 0.75)
    _wait(w)
    assert len(dock.points) == 2
    c1, c2 = dock.curve(1), dock.curve(2)
    assert c1.unit == c2.unit == "V"
    assert "测试阶跃" in dock.readings[1].title
    assert c1.time[np.flatnonzero(c1.values > 0.1)[0]] < c2.time[np.flatnonzero(c2.values > 0.1)[0]]
    dock.choose_difference((2, 1))
    assert dock.delta is not None and np.max(abs(dock.delta.values)) > 0.01
    _wire(w, "SENSE", 0.75)
    assert list(dock.points) == [1, 2]
    dock.channel_menu(1)
    dock.channel_popup.actions()[1].trigger()
    dock.channel_popup.hide()
    assert dock.curve(1).unit == "A" and not dock.delta
    dock.tracks.click()
    assert dock.scope.separate
    scope = dock.scope
    QTest.mouseClick(scope, Qt.RightButton, pos=QPoint(scope.width() // 2, 58))
    app.processEvents()
    assert scope.probe_visible
    for row in range(2):
        curve = dock.curve(row + 1)
        assert dock.table.item(row, 4).text() == engineering(curve.at(scope.cursors[1]), curve.unit, 7)
    dock.table.cellWidget(0, 0).click()
    assert len(scope.selected) == len(w.view.wave_markers) == 1
    dock.table.cellWidget(0, 6).click()
    assert list(dock.points) == [2]
    assert w.view.wave_markers[0][0] == 2


def test_hide_reopen_keep_points_but_switch_board_drops_them(home, app):
    w, dock = home, home.waves
    _pin(w, "R2.1")
    _wait(w)
    dock.close_button.click()
    app.processEvents()
    assert dock.isHidden() and not w.view.wave_markers
    _pin(w, "J2.1")
    assert w.view.probe_visible and dock.isHidden() and len(dock.points) == 1
    QTest.keyClick(w.view, Qt.Key_4, Qt.ControlModifier)
    app.processEvents()
    assert dock.isVisible() and len(w.view.wave_markers) == 1
    for key in ("vertical", "horizontal", "auto"):
        w.deck.arrange(key)
        app.processEvents()
        assert w.view.width() >= 320 and dock.scope.width() >= 236
    w.resize(760, 560)
    app.processEvents()
    assert w.width() == 760 and dock.isVisible()
    assert w.view.geometry().intersected(dock.geometry()).isEmpty()
    w.install(Project.create())
    assert dock.isHidden() and not dock.points and not dock.live and not dock.readings


def test_click_while_wiring_does_not_create_a_scope_probe(home):
    w = home
    w.quick.begin("端子连接")
    QTest.keyClick(w.quick, Qt.Key_Return)
    aim = w.editor.pin_widgets["load", "positive"][1]
    aim.click()
    _pin(w, "J3.1")
    assert not w.editor.picking and not w.waves.points
    assert w.project.case.loads[0].positive == ("J3.1",)


def test_opening_plot_keeps_a_zoomed_edge_point_visible(home):
    w = home
    view = w.view
    pad = w.project.board.pad("J2.1")
    view.zoom(2)
    view.center = QPointF(pad.pos[0] - 0.43 * view.width() / view.scale, pad.pos[1])
    _pin(w, pad.name)
    _wait(w)
    assert w.waves.points[1].obj is pad
    assert view.rect().contains(view.transform().map(QPointF(*pad.pos)).toPoint())


def test_rapid_clicks_keep_eight_traces_plus_the_difference(home):
    w, dock = home, home.waves
    for n in range(8):
        _wire(w, "SENSE", 0.16 + n * 0.095)
    _wait(w)
    dock.choose_difference((1, 8))
    assert len(w.view.wave_markers) == len(dock.points) == 8
    assert len(dock.scope.selected) == 9 and dock.scope.selected[-1] == "Δ P1−P8"
    assert len(dock.scope.plot_groups()) == 2 and dock.scope.grab().width() > 0
    _pin(w, "J2.1")
    assert len(dock.points) == 8 and "最多" in dock.hint.text()
    dock.remove(1)
    assert dock.delta is None
    _pin(w, "J2.1")
    dock.clear()
    QTest.qWait(80)
    assert not dock.queued and not dock.readings and not w.view.wave_markers and not dock.scope.capture


def test_lab_link_uses_live_capture_and_does_not_guess_unmapped_nodes(home, app):
    try:
        find_engine()
    except DesignError:
        pytest.skip("requires ngspice")
    w, dock = home, home.waves
    project = Project.load(Path("examples/SF-01-signals.sform"))
    w.install(project)
    for mapped in (True, False):
        lab = SignalLab(w, "step", autorun=False)
        lab.show()
        lab.activateWindow()
        lab.completed.connect(lambda ok, dialog=lab: dialog.link_board() if ok else dialog.reject())
        if mapped:
            lab.reopen(1)
        else:
            lab.start()
        QTimer.singleShot(15000, lab, lab.reject)
        lab.exec()
        _wait(w)
        assert dock.isVisible() and dock.live.capture is lab.results.scope.capture
        if mapped:
            assert {p.obj.net for p in dock.points.values()} == {"SCL", "SDA"}
            assert all(r.capture is dock.live.capture for r in dock.readings.values())
            assert {dock.curve(k).name for k in dock.points} == {"V(SCL)", "V(SDA)"}
            dock.clear()
        else:
            assert dock.preview and not dock.points and "V(OUT)" in dock.scope.selected
            _pin(w, "J2.1")
            _wait(w)
            assert not dock.curve(1) and dock.preview
            dock.bind_channel(1, "V(OUT)")
            assert not dock.preview and "手动" in dock.hint.text()
            assert not dock.comparable(1, 1)
        lab.deleteLater()
        app.processEvents()


def test_surface_mount_pads_without_plating_flag_are_not_mounting_holes():
    p = Project.create()
    b = p.board
    b.pads = [replace(pin, plated=False) if pin.net == "SENSE" else pin for pin in b.pads]
    b.__dict__.pop("by_id", None)
    pads = route_options(b)["SENSE"]
    assert len(pads) == 2 and not any(pin.drill for pin in pads)
    readings = Session().solve(p, None, [Spot(i, pin, 0, pin.pos) for i, pin in enumerate(pads, 1)])
    assert {r.selected().name for r in readings.values()} == {"V(TX)", "V(RX)"}


def test_scope_does_not_extrapolate_or_permit_unrelated_differences(home):
    a = Curve("a", np.array([0.0, 1.0, 3.0]), np.array([1.0, 3.0, 4.0]), "V", "")
    b = Curve("b", np.array([0.5, 1.5, 2.0]), np.array([1.0, 1.0, 2.0]), "V", "")
    delta = subtract("a − b", a, b)
    np.testing.assert_allclose(delta.time, [0.5, 1.0, 1.5, 2.0])
    np.testing.assert_allclose(delta.values, [1.0, 2.0, 2.25, 1.5])
    assert b.at(0.0) is None
    scope = home.waves.scope
    scope.display({"P1": (1, a), "P2": (2, b)})
    assert np.isnan(scope.values_at(0, b.values, "V", "P2"))
    assert scope.values_at(1, b.values, "V", "P2") == 1.0
    with pytest.raises(DesignError):
        subtract("bad", a, replace(b, unit="A"))
