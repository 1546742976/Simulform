"""PCB readout selection, layer isolation and pointer behaviour."""

import pytest
from PySide6.QtCore import QPoint, QPointF, Qt
from PySide6.QtTest import QTest

from simulform.batch import solve_cases
from simulform.project import Project
from simulform.ui.canvas import Canvas


@pytest.fixture(scope="module")
def rated():
    project = Project.create()
    runs = {}
    assert not solve_cases(project, [1], lambda i, r: runs.update({i: r}))
    return project.board, runs[1]


@pytest.fixture
def canvas(app, rated):
    view = Canvas()
    view.resize(790, 386)
    view.set_board(rated[0])
    view.set_run(rated[1])
    view.show()
    app.processEvents()
    yield view
    view.close()


def click(view, x, y):
    pt = view.transform().map(QPointF(x, y)).toPoint()
    QTest.mouseClick(view, Qt.LeftButton, pos=pt)
    view.grab()
    return pt


def test_pad_and_terminal_results_survive_zoom_but_not_new_inputs(canvas):
    picked = []
    canvas.picked.connect(picked.append)
    pt = click(canvas, 62, 32)
    assert picked == [canvas.board.pad("J2.1")] and canvas.highlight == "+5V"
    assert canvas.probe_visible and "J2.1" in canvas.probe.title
    readings = dict(canvas.probe.values)
    assert readings["支路电流"] == "0.600 A"
    assert float(readings["端子电位"].split()[0]) == pytest.approx(canvas.run.meta["terminal_v"]["J2.1"])
    assert readings["回路压降"].endswith(" mV")
    canvas.zoom(2, QPointF(pt))
    canvas.grab()
    assert canvas.probe_visible and not canvas.probe_rect.contains(pt)
    QTest.mouseClick(canvas, Qt.LeftButton, pos=canvas.probe_close.center().toPoint())
    assert not canvas.probe_visible and canvas.has_probe and len(picked) == 1
    assert canvas.reopen_probe() and dict(canvas.probe.values) == readings
    canvas.set_run(None)
    assert not canvas.probe.values and "F5" in canvas.probe.note
    QTest.keyClick(canvas, Qt.Key_Escape)
    assert not canvas.probe_visible
    canvas.set_board(Project.create().board)
    assert not canvas.has_probe and not canvas.reopen_probe()


def test_wire_region_via_and_thermal_point(canvas):
    click(canvas, 30, 32)
    assert "走线" in canvas.probe.title and "线宽 1.6 mm" in canvas.probe.geometry
    assert dict(canvas.probe.values)["电流密度"].endswith(" A/mm²")
    click(canvas, 41.32, 32)
    assert "过孔" in canvas.probe.title and "孔径 0.4 mm" in canvas.probe.geometry
    assert "L1→2 电流" in canvas.probe.text and "L2→3 电流" not in canvas.probe.text
    canvas.set_field("density")
    assert "孔壁" in canvas.probe.text and "无本层铜面电流密度" in canvas.probe.note
    canvas.set_layer(1)
    assert not canvas.probe_visible
    click(canvas, 41.32, 32)
    assert "L1→2 电流" in canvas.probe.text and "L2→3 电流" in canvas.probe.text
    canvas.set_field("drop")
    click(canvas, 14, 36)
    assert "铺铜" in canvas.probe.title and canvas.probe.net == "GND"
    assert canvas.probe.values[0][0] == "压降" and "L2" in canvas.probe.location
    canvas.set_layer(0)
    canvas.set_field("rise")
    click(canvas, 20, 36)
    assert canvas.probe.title == "场图测点" and not canvas.probe.net
    assert canvas.probe.values[0][0] == "温升"
    assert dict(canvas.probe.values)["板面温度"].endswith(" °C")
    click(canvas, 4, 4)
    assert not canvas.probe_visible and not canvas.has_probe


def test_reject_foreign_net_even_with_a_mesh_hit(canvas, monkeypatch):
    hit = canvas.run.probe(30, 32, 0)
    monkeypatch.setattr(canvas.run, "probe", lambda *args: hit)
    # The SCL pin occupies the same layer but is not in the power solution.
    pt = click(canvas, 30.75, 17)
    assert canvas.probe.net == "SCL" and "无本层电气数据" in canvas.probe.note
    assert not ({"电位", "压降", "电流密度"} & dict(canvas.probe.values).keys())
    messages = []
    canvas.info.connect(messages.append)
    QTest.mouseMove(canvas, pt)
    assert messages and "SCL" in messages[-1] and " mV" not in messages[-1]


def test_picking_drag_and_blank_do_not_open_a_probe(canvas):
    canvas.probe_enabled = lambda: False
    click(canvas, 62, 32)
    assert not canvas.has_probe and canvas.selected.name == "J2.1"
    canvas.probe_enabled = True
    pt = click(canvas, 62, 32)
    assert canvas.probe_visible
    click(canvas, 20, 36)
    assert not canvas.has_probe
    QTest.mousePress(canvas, Qt.LeftButton, pos=pt)
    QTest.mouseMove(canvas, pt + QPoint(24, 16))
    QTest.mouseRelease(canvas, Qt.LeftButton, pos=pt + QPoint(24, 16))
    assert not canvas.has_probe
    QTest.mousePress(canvas, Qt.LeftButton, pos=pt)
    canvas.zoom(1.1, QPointF(pt))
    QTest.mouseRelease(canvas, Qt.LeftButton, pos=pt)
    assert not canvas.has_probe


def test_small_callout_keeps_mark_and_close_button_visible(canvas, app):
    canvas.setMinimumHeight(120)
    canvas.resize(350, 135)
    app.processEvents()
    pt = click(canvas, 32, 32)
    assert canvas.probe_visible and not canvas.probe_rect.contains(pt)
    assert canvas.rect().contains(canvas.probe_rect.toAlignedRect())
    assert canvas.probe_rect.contains(canvas.probe_close)
    assert canvas.accessibleDescription() == canvas.probe.text


def test_wide_canvas_uses_space_beside_layer_names_and_above_legend(canvas, app):
    canvas.resize(1150, 420)
    app.processEvents()
    canvas.set_field("drop")
    canvas.fit()
    bounds = canvas.transform().mapRect(canvas.edge.boundingRect())
    assert bounds.height() > canvas.height() - 80
    assert bounds.bottom() <= canvas.height() - 39
    for k in range(len(canvas.board.layers)):
        canvas.set_layer(k)
        assert canvas.scale == canvas.fit_scale()
        assert bounds.left() > 35 + canvas.fontMetrics().horizontalAdvance(canvas._layer_caption(k))


def test_component_gap_shows_own_heat_and_pins_but_no_foreign_copper(canvas, monkeypatch):
    click(canvas, 30, 21)
    assert canvas.probe.title == "焊盘  U1.17"
    assert dict(canvas.probe.values)["元件热源"] == "0.150 W"
    hit = canvas.run.probe(30, 32, 0)
    monkeypatch.setattr(canvas.run, "probe", lambda *args: hit)
    click(canvas, 32.5, 21)
    assert canvas.probe.title == "元件  U1" and not canvas.probe.net
    assert "焊盘范围" in canvas.probe.source and "QFN-16" in canvas.probe.geometry
    assert "SF-CTRL" in canvas.probe.geometry and "U1.17  GND" in canvas.probe.pins
    assert dict(canvas.probe.values)["元件热源"] == "0.150 W"
    assert not ({"电位", "压降", "电流密度", "支路电流"} & dict(canvas.probe.values).keys())
    canvas.clear_probe()
    assert canvas.reopen_probe() and canvas.selected is None and not canvas.highlight
    canvas.set_run(None)
    assert "U1.1" in canvas.probe.pins and not canvas.probe.values


def test_component_silk_outline_and_rated_connector(canvas):
    click(canvas, 64.6, 29.5)
    assert canvas.probe.title == "元件  J2" and "丝印" in canvas.probe.source
    assert dict(canvas.probe.values)["支路电流"] == "0.600 A"
    click(canvas, 65.4, 29.5)
    assert not canvas.has_probe
    click(canvas, 62, 29.5)
    assert canvas.probe.title == "元件  J2"
    canvas.set_layer(1)
    click(canvas, 62, 29.5)
    assert canvas.probe.title.startswith("铺铜")


def test_component_current_needs_both_terminals_on_same_part(canvas, monkeypatch):
    # Model a series device across its own pins and a cable to another part.
    scenario = canvas.run.meta["scenario"]
    links = [
        {"name": "series", "a": "R1.1", "b": "R1.2"},
        {"name": "cable", "a": "R1.1", "b": "R2.2"},
    ]
    branch = dict(kind="link", net="ADC", y_mm=13, drop_v=0.5, loss_w=0.05)
    branches = [
        dict(branch, id="series", x_mm=18, current_a=0.1),
        dict(branch, id="cable", x_mm=19, current_a=0.7),
    ]
    monkeypatch.setitem(scenario, "links", links)
    monkeypatch.setitem(canvas.run.meta, "branches", branches)
    click(canvas, 18, 13)
    assert canvas.probe.title == "元件  R1"
    assert dict(canvas.probe.values)["1→2 电流"] == "0.100 A"
    assert "0.700 A" not in canvas.probe.text
