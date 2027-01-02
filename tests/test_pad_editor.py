"""Exercise the actual dock controls, including re-entry from a board refresh."""

import numpy as np
import pytest
from PySide6.QtCore import QPoint, QPointF, Qt
from PySide6.QtGui import QWheelEvent
from PySide6.QtTest import QTest

from simulform.project import Project
from simulform.signals.pad_stimulus import MAX_POINTS, Drive, Load
from simulform.ui.pad_editor import PadEditor
from simulform.ui.style import theme


@pytest.fixture
def panel(app):
    editor = PadEditor()
    pad = Project.create().board.pad("U1.8")
    editor.edit(pad, Drive(), ["GND", "VCC"], "GND")
    editor.resize(286, 380)
    editor.show()
    editor.activateWindow()
    app.processEvents()
    yield editor
    editor.close()


def choose(field, code):
    index = field.findData(code)
    assert index >= 0
    field.setCurrentIndex(index)


def test_live_precision_invalid_draft_and_parent_refresh(panel, app):
    received = []

    def refresh(item, ref):
        received.append((item, ref))
        panel.edit(panel.pad, item, ["GND", "VCC"], ref)

    panel.changed.connect(refresh)
    assert panel.focus_field("frequency_hz")
    field = panel.fields["frequency_hz"]
    assert field.selectedText() == "100"
    field.setText("1.2345678901234567 MHz")
    assert field.hasFocus() and field.text() == "1.2345678901234567 MHz"
    assert received == [(Drive(frequency_hz=1234567.8901234567), "GND")]
    field.setText("0 Hz")
    app.processEvents()
    assert panel.errors["frequency_hz"].isVisible()
    assert len(received) == 1 and panel.item == received[0][0] == panel.preview.item
    field.setText("1e5")
    assert panel.errors["frequency_hz"].isHidden()
    assert len(received) == 2 and panel.item == Drive()
    QTest.keyClick(field, Qt.Key_Return)
    assert field.text() == "100 kHz" and len(received) == 2
    choose(panel.fields["reference"], "VCC")
    assert received[-1] == (panel.item, "VCC") and len(received) == 3


@pytest.mark.parametrize(
    ("key", "increment"),
    [("frequency_hz", 1e4), ("amplitude", 0.1), ("duty_pct", 1)],
)
def test_focused_wheel_key_and_step_buttons(panel, app, key, increment):
    changes = []
    panel.changed.connect(lambda item, _: changes.append(getattr(item, key)))
    field = panel.fields[key]
    start = getattr(panel.item, key)
    wheel = QWheelEvent(
        QPointF(4, 5),
        QPointF(4, 5),
        QPoint(),
        QPoint(0, 120),
        Qt.NoButton,
        Qt.NoModifier,
        Qt.NoScrollPhase,
        False,
    )
    panel.focus_field("kind")
    app.sendEvent(field, wheel)
    assert not changes
    panel.focus_field(key)
    app.sendEvent(field, wheel)
    QTest.keyClick(field, Qt.Key_Down)
    panel.steppers[key, 1].click()
    panel.steppers[key, -1].click()
    assert changes == pytest.approx([start + increment, start, start + increment, start])


def test_custom_vertices_are_checked_and_preview_preserves_narrow_pulse(panel, app):
    assert not panel.focus_field("points") and panel.fields["shape"].hasFocus()
    choose(panel.fields["shape"], "custom")
    assert panel.focus_field("points")
    points = panel.fields["points"]
    assert not panel.field_available("duty_pct")
    assert not panel.field_available("edge_s")
    original = panel.item
    points.setPlainText("0 0\n50 1\n50 .5\n100 0")
    app.processEvents()
    error = panel.errors["points"]
    assert panel.item == original and error.isVisible()
    viewport = panel.scroll.viewport()
    assert viewport.rect().contains(error.mapTo(viewport, error.rect().center()))
    points.setPlainText("0,0\n49.9999 0\n50% 1\n50.0001，0\n100 0")
    assert panel.errors["points"].isHidden() and len(panel.item.points) == 5
    x, y = panel.preview.values
    assert len(x) == len(y) and np.max(y) == pytest.approx(3.3)
    points.setPlainText("0 0;20 .5;100 1")
    assert panel.item.points == ((0, 0), (20, 0.5), (100, 1))
    assert panel.field_available("edge_s")
    app.processEvents()
    assert panel.scroll.horizontalScrollBar().maximum() == 0


def test_source_shape_and_unit_switches(panel):
    for shape, enabled in (
        ("dc", set()),
        ("sine", {"frequency_hz", "phase_deg"}),
        ("triangle", {"frequency_hz", "phase_deg"}),
        ("saw", {"frequency_hz", "phase_deg", "edge_s"}),
        ("square", {"frequency_hz", "phase_deg", "duty_pct", "edge_s"}),
    ):
        choose(panel.fields["shape"], shape)
        assert {key for key in panel.fields if panel.field_available(key)} == (
            enabled | {"kind", "shape", "amplitude", "offset", "resistance_ohm", "reference"}
        )
    panel.fields["amplitude"].setText("-10 V")
    assert panel.errors["amplitude"].isVisible()
    choose(panel.fields["kind"], "current")
    assert panel.errors["amplitude"].isHidden()
    assert panel.fields["amplitude"].text() == "1 mA"
    assert panel.fields["resistance_ohm"].text() == "1 MΩ"
    panel.fields["amplitude"].setText("35 mA")
    panel.fields["offset"].setText("-2 µA")
    panel.fields["edge_s"].setText("2.5ns")
    panel.fields["phase_deg"].setText("45 °")
    panel.fields["resistance_ohm"].setText("1.5 MΩ")
    assert panel.item == Drive(
        kind="current",
        amplitude=0.035,
        offset=-2e-6,
        edge_s=2.5e-9,
        phase_deg=45,
        resistance_ohm=1.5e6,
    )
    panel.fields["duty_pct"].setText("100%")
    panel.steppers["duty_pct", 1].click()
    assert panel.fields["duty_pct"].value() == 100


def test_source_levels_are_independent_and_ideal_ground_keeps_empty_id(panel):
    voltage = Drive(amplitude=12.5, offset=-1.0, resistance_ohm=75)
    panel.edit(panel.pad, voltage, ["", "GND"], "GND")
    changed = []
    panel.changed.connect(lambda item, ref: changed.append((item, ref)))
    choose(panel.fields["reference"], "")
    assert panel.fields["reference"].currentText() == "独立理想地"
    assert changed == [(voltage, "")]
    choose(panel.fields["kind"], "current")
    assert changed[-1] == (Drive(kind="current", amplitude=1e-3, resistance_ohm=1e6), "")
    panel.fields["amplitude"].setText("35mA")
    panel.fields["offset"].setText("10µA")
    panel.fields["resistance_ohm"].setText("1.5 MΩ")
    panel.fields["frequency_hz"].setText("50 MHz")
    current = panel.item
    choose(panel.fields["kind"], "voltage")
    assert panel.item == Drive(amplitude=12.5, offset=-1.0, resistance_ohm=75, frequency_hz=50e6)
    assert panel.fields["resistance_ohm"].value() == 75
    choose(panel.fields["kind"], "current")
    assert panel.item == current
    panel.edit(Project.create().board.pad("U1.7"), Drive(), [""], "")
    choose(panel.fields["kind"], "current")
    assert panel.item == Drive(kind="current", amplitude=1e-3, resistance_ohm=1e6)


def test_load_uses_shared_return_and_only_relevant_components(panel, app):
    changes = []
    panel.changed.connect(lambda item, ref: changes.append((item, ref)))
    panel.edit(panel.pad, Load(), ["GND", "VCC"], "VCC")
    assert not changes and panel.reference == "VCC"
    assert not panel.field_available("reference") and not panel.fields["reference"].isEnabled()
    assert panel.fields["reference"].currentText() == "VCC"
    for kind, keys in (
        ("resistor", {"resistance_ohm"}),
        ("capacitor", {"capacitance_f"}),
        ("rc", {"resistance_ohm", "capacitance_f"}),
        ("rl", {"resistance_ohm", "inductance_h"}),
        ("current", {"current_a"}),
    ):
        choose(panel.fields["kind"], kind)
        assert {key for key in panel.fields if panel.field_available(key)} == keys | {"kind"}
        app.processEvents()
        assert panel.scroll.horizontalScrollBar().maximum() == 0
        assert panel.preview.item == panel.item and panel.preview.values is None
    panel.fields["current_a"].setText("35mA")
    choose(panel.fields["kind"], "rc")
    panel.fields["capacitance_f"].setText("10pF")
    panel.fields["resistance_ohm"].setText("1.5 kΩ")
    choose(panel.fields["kind"], "rl")
    panel.fields["inductance_h"].setText("2.7 µH")
    assert changes[-1] == (Load("rl", 1500, 1e-11, 2.7e-6, 0.035), "VCC")


def test_narrow_dark_panel_focus_and_close_keep_accepted_edit(panel, app):
    previous = app.dark
    actions = []
    panel.closeRequested.connect(lambda: actions.append("close"))
    panel.removeRequested.connect(lambda: actions.append("remove"))
    try:
        theme(app, True)
        app.processEvents()
        assert panel.focus_field("reference")
        app.processEvents()
        field = panel.fields["reference"]
        viewport = panel.scroll.viewport()
        assert viewport.rect().contains(field.mapTo(viewport, field.rect().center()))
        assert panel.scroll.horizontalScrollBar().maximum() == 0
        assert not panel.grab().isNull()
        panel.fields["amplitude"].setText("1.75 V")
        panel.fields["amplitude"].setText("bad")
        panel.close_button.click()
        assert actions == ["close"] and panel.item.amplitude == 1.75
        panel.remove_button.click()
        assert actions == ["close", "remove"]
    finally:
        theme(app, previous)


def test_switch_and_return_controls_keep_narrow_panel_and_unknown_drafts_safe(panel, app):
    switches, returns = [], []
    panel.portRequested.connect(lambda pin, role: switches.append((pin, role)))
    panel.returnChanged.connect(returns.append)
    ports = {("U1.8", "source"): "信号源 U1.8", ("J4.4", "source"): "信号源 J4.4"}
    contacts = {"g1": "J1.2", "g2": "J2.2", "g3": "U1." + "4" * 130}
    panel.routing(ports, True, contacts, "J1.2", "")
    assert panel.focus_field("return_pin")
    app.processEvents()
    pin = panel.fields["return_pin"]
    assert pin.currentText() == "自动 · J1.2"
    assert not panel.scroll.horizontalScrollBar().maximum()
    pin.lineEdit().selectAll()
    QTest.keyClicks(pin.lineEdit(), "unconnected")
    QTest.keyClick(pin.lineEdit(), Qt.Key_Return)
    assert pin.currentText() == "自动 · J1.2" and not returns
    choose(pin, "g2")
    assert returns == ["g2"]
    panel.routing(ports, True, contacts, "J1.2", "g2")
    assert not switches and returns == ["g2"]
    panel.fields["port"].setCurrentIndex(1)
    assert switches == [("J4.4", "source")]
    panel.response(
        2, dict(low_v=1.9, high_v=2.3, low_return_v=-0.0015, high_return_v=0.002, mean_w=1.0, peak_a=0.2)
    )
    assert panel.readouts["low_return_v"].text() == "-1.5 mV"
    assert panel.readouts["high_return_v"].text() == "2 mV"
    panel.response(2, dict(min_a=-0.004, peak_a=0.012))
    assert "倒灌" in panel.parallel_warning.text() and "-4 mA" in panel.parallel_warning.text()
    panel.response(2, dict(low_v=1.9, high_v=2.3, mean_w=1.0, peak_a=0.2))
    assert "倒灌" not in panel.parallel_warning.text()
    assert panel.readouts["low_return_v"].isHidden() and panel.readout_labels["high_return_v"].isHidden()


def test_invalid_keystrokes_undo_prefixes_without_replacing_draft(panel):
    changes = []
    panel.changed.connect(lambda item, _: changes.append(item.duty_pct))
    duty = panel.fields["duty_pct"]
    duty.setFocus()
    duty.selectAll()
    QTest.keyClicks(duty, "35")
    QTest.keyClick(duty, Qt.Key_Return)
    duty.selectAll()
    QTest.keyClicks(duty, "105")
    assert changes == [3, 35, 1, 10, 35]
    assert panel.item.duty_pct == panel.preview.item.duty_pct == 35
    assert duty.text() == "105" and panel.errors["duty_pct"].isVisible()
    QTest.keyClick(duty, Qt.Key_Backspace)
    assert panel.item.duty_pct == 10 and panel.errors["duty_pct"].isHidden()
    duty.selectAll()
    QTest.keyClicks(duty, "135")
    assert duty.text() == "135" and panel.item.duty_pct == 10
    panel.steppers["duty_pct", 1].click()
    assert duty.value() == panel.item.duty_pct == 11
    duty.selectAll()
    QTest.keyClicks(duty, "125")
    assert panel.item.duty_pct == 11


def test_custom_drag_changes_model_and_text_once_per_position(panel, app):
    panel.edit(panel.pad, Drive(shape="custom", phase_deg=90), [""], "")
    app.processEvents()
    view = panel.preview
    points = panel.fields["points"]
    updates = []
    panel.changed.connect(lambda item, ref: updates.append((item, ref, points.toPlainText())))
    first, middle, last = view.point_positions()
    assert first.y() == last.y() and middle.y() < first.y()
    start = middle.toPoint()
    QTest.mousePress(view, Qt.LeftButton, Qt.NoModifier, start)
    assert not updates
    for n in (1, 2):
        target = start + QPoint(8 * n, 10 * n)
        QTest.mouseMove(view, target)
        assert len(updates) == n
        item, ref, text = updates[-1]
        assert item == view.item == panel.item and item.phase_deg == 90 and ref == ""
        x, y = item.points[1]
        assert 50 < x < 100 and 0 < y < 1
        assert tuple(map(float, text.splitlines()[1].split())) == (x, y)
    QTest.mouseRelease(view, Qt.LeftButton, Qt.NoModifier, target)
    assert len(updates) == 2
    assert panel.scroll.horizontalScrollBar().maximum() == 0


def test_custom_drag_keeps_endpoints_and_order(panel, app):
    choose(panel.fields["shape"], "custom")
    app.processEvents()
    view = panel.preview

    def drag(index, delta):
        start = view.point_positions()[index].toPoint()
        QTest.mousePress(view, Qt.LeftButton, Qt.NoModifier, start)
        QTest.mouseMove(view, start + delta)
        QTest.mouseRelease(view, Qt.LeftButton, Qt.NoModifier, start + delta)

    drag(0, QPoint(35, -70))
    assert panel.item.points[0] == (0, 1) and panel.field_available("edge_s")
    drag(-1, QPoint(-50, -16))
    assert panel.item.points[-1][0] == 100 and 0 < panel.item.points[-1][1] < 1
    drag(1, QPoint(120, 70))
    assert 50 < panel.item.points[1][0] < 100 and panel.item.points[1][1] == 0
    panel.item.validate()
    panel.fields["points"].setPlainText("0 0\n20 1\n20.0000001 .1\n100 1")
    drag(2, QPoint(0, -8))
    assert panel.item.points[2][0] == 20.0000001


def test_custom_double_click_insert_right_click_delete_and_protect_ends(panel, app):
    choose(panel.fields["shape"], "custom")
    app.processEvents()
    view = panel.preview
    initial = panel.item
    updates = []
    panel.changed.connect(lambda item, _: updates.append(item))
    target = view.plot_rect().topLeft().toPoint() + QPoint(37, 7)
    QTest.mouseDClick(view, Qt.LeftButton, Qt.NoModifier, target)
    assert len(updates) == 1 and len(panel.item.points) == 4
    assert 0 < panel.item.points[1][0] < 50
    assert len(panel.fields["points"].toPlainText().splitlines()) == 4
    QTest.mouseDClick(view, Qt.LeftButton, Qt.NoModifier, target)
    for i in (0, -1):
        QTest.mouseClick(view, Qt.RightButton, Qt.NoModifier, view.point_positions()[i].toPoint())
    assert len(updates) == 1
    QTest.mouseClick(view, Qt.RightButton, Qt.NoModifier, target)
    assert len(updates) == 2 and panel.item == initial
    assert len(panel.fields["points"].toPlainText().splitlines()) == 3


def test_dense_curve_obeys_limit_and_tracks_edited_row(panel, app):
    points = tuple((100 * i / (MAX_POINTS - 1), 0.0) for i in range(MAX_POINTS))
    panel.edit(panel.pad, Drive(shape="custom", points=points), [""], "")
    app.processEvents()
    view = panel.preview
    QTest.mouseDClick(view, Qt.LeftButton, Qt.NoModifier, QPoint(62, 39))
    assert panel.item.points == points
    end = view.point_positions()[-1].toPoint()
    QTest.mousePress(view, Qt.LeftButton, Qt.NoModifier, end)
    QTest.mouseRelease(view, Qt.LeftButton, Qt.NoModifier, end - QPoint(0, 20))
    assert panel.item.points[-1][1] > 0
    assert panel.fields["points"].textCursor().blockNumber() == MAX_POINTS - 1


def test_invalid_text_cannot_be_overwritten_by_canvas(panel, app):
    choose(panel.fields["shape"], "custom")
    app.processEvents()
    view = panel.preview
    updates = []
    panel.changed.connect(lambda item, _: updates.append(item))
    raw = "0 0\n25 .25\n25 1\n100 0"
    panel.fields["points"].setPlainText(raw)
    middle = view.point_positions()[1].toPoint()
    QTest.mousePress(view, Qt.LeftButton, Qt.NoModifier, middle)
    QTest.mouseRelease(view, Qt.LeftButton, Qt.NoModifier, middle + QPoint(28, 12))
    QTest.mouseDClick(view, Qt.LeftButton, Qt.NoModifier, middle + QPoint(33, 30))
    QTest.mouseClick(view, Qt.RightButton, Qt.NoModifier, middle)
    assert not updates
    assert panel.fields["points"].toPlainText() == raw
    assert panel.errors["points"].isVisible()
    panel.fields["points"].setPlainText("0 0\n50 1\n100 0")
    QTest.mouseClick(view, Qt.RightButton, Qt.NoModifier, middle)
    assert len(updates) == 1 and panel.item.points == ((0, 0), (100, 0))


def test_only_custom_preview_is_editable_and_pad_response_survives(panel, app):
    panel.response(3, dict(low_v=1.5, high_v=2, peak_a=0.003, mean_w=0.01))
    assert panel.response_box.isVisible() and "1.5" in panel.readouts["low_v"].text()
    choose(panel.fields["shape"], "custom")
    app.processEvents()
    assert panel.preview.custom
    choose(panel.fields["shape"], "sine")
    app.processEvents()
    assert not panel.preview.custom and panel.preview.height() == 90
    QTest.mouseDClick(panel.preview, Qt.LeftButton, Qt.NoModifier, QPoint(78, 33))
    assert panel.item == Drive(shape="sine")
    assert panel.response_box.isVisible() and "P3" in panel.response_title.text()
