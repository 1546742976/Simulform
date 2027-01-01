"""Probes follow actual curves and the details shelf gives its space back."""

import pytest
from PySide6.QtCore import QPoint, QRectF, Qt
from PySide6.QtTest import QTest

from simulform.signals.capture import Capture
from simulform.signals.lab import recipe, run_lab
from simulform.ui.scope import Scope
from simulform.ui.wavepane import WavePane


def click(plot, position, button=Qt.LeftButton):
    QTest.mouseClick(plot, button, pos=position)
    assert not plot.grab().isNull() and plot.probe_visible
    assert QRectF(plot.rect()).contains(plot.probe_card.rect)
    assert plot.accessibleDescription() == plot.probe_card.text
    return plot.probe_card.text


def test_scope_interpolates_full_resolution_and_tracks_both_cursors(app):
    scope = Scope()
    scope.resize(718, 360)
    scope.show()
    scope.set_capture(Capture("time", [0, 1], {"OUT": [2, 6], "I": [0.001, 0.001]}, {"OUT": "V", "I": "A"}))
    app.processEvents()
    a = scope.area()
    upper = QPoint(int(a.center().x()), int(a.top() + a.height() * 0.25))
    lower = QPoint(int(a.right()), int(a.top() + a.height() * 0.75))
    text = click(scope, upper)
    assert scope.cursors[0] == 0.5
    assert "500 ms" in text and "OUT" in text and "4 V" in text and "插值" in text
    text = click(scope, lower, Qt.RightButton)
    assert scope.active == 1 and scope.cursors[1] == 1
    assert "1 s" in text and "I" in text and "1 mA" in text and "采样点" in text
    QTest.mouseMove(scope, upper)
    assert scope.probe_card.text == text
    scope.zoom(2, lower.x())
    assert "1 mA" in click(scope, lower, Qt.RightButton)
    QTest.keyClick(scope, Qt.Key_Escape)
    assert not scope.probe_visible and not scope.probe_card.text
    scope.reopen_probe()
    assert scope.probe_visible
    scope.set_selected(["OUT"])
    assert not scope.probe_visible
    scope.close()


def test_frequency_discrete_codes_and_single_point(app):
    scope = Scope()
    scope.resize(718, 360)
    scope.show()
    app.processEvents()
    mid = scope.area().center().toPoint()
    scope.set_capture(Capture("frequency", [1, 100], {"VIN": [1.0, 0.01]}, {"VIN": "V"}))
    scope.set_selected(["VIN 幅值"])
    text = click(scope, mid)
    assert all(s in text for s in ("10 Hz", "VIN 幅值", "-20 dB"))
    scope.set_capture(Capture("time", [0, 1], {"ADC": [17, 19]}, {"ADC": "code"}))
    text = click(scope, mid)
    assert "17 code" in text and "保持值" in text and scope.readings()[0][1] == "17 code"
    scope.set_capture(Capture("point", [0], {"I(R1)": [-0.00025]}, {"I(R1)": "A"}))
    text = click(scope, mid)
    assert "直流工作点" in text and "I(R1)" in text and "-250 µA" in text
    scope.set_capture(Capture("frequency", [20e6], {"S11": [1j]}, {"S11": ""}))
    scope.set_selected(["S11 相位"])
    text = click(scope, mid)
    assert "20 MHz" in text and "S11 相位" in text and "90 °" in text
    scope.close()


@pytest.mark.parametrize(
    ("key", "modes"),
    [
        ("usb", ["eye", "response"]),
        ("patch", ["polar", "port", "impedance"]),
        ("touchstone", ["smith"]),
    ],
)
def test_probes_follow_diagram_modes_and_clear_stale_results(app, key, modes):
    pane = WavePane()
    pane.resize(885, 560)
    pane.show()
    pane.set_capture(run_lab(recipe(key)))
    plot = pane.chart
    for mode in modes:
        assert pane.show_view(mode)
        app.processEvents()
        assert not plot.probe_visible
        text = click(plot, plot.geom.center().toPoint())
        current = plot.current
        if mode == "eye":
            assert plot.chart.eye["channel"] in text and "UI" in text and "V" in text
        else:
            assert "°" in text if mode == "polar" else "Hz" in text
            assert any(value in text for value in list(plot.read().values())[1:])
        QTest.keyClick(plot, Qt.Key_Right)
        assert plot.current == min(current + 1, len(plot.chart.axis) - 1)
        assert not plot.grab().isNull()
        QTest.keyClick(plot, Qt.Key_Escape)
        assert not plot.probe_visible and pane.reopen_probe()
    pane.invalidate()
    assert not pane.reopen_probe() and not plot.probe_visible and not pane.tools_button.isEnabled()
    pane.close()


@pytest.mark.parametrize("compact", [False, True])
def test_expand_collapse_and_focus_return_space_to_plot(app, compact):
    pane = WavePane(compact=compact)
    pane.resize(680, 525)
    pane.show()
    capture = run_lab(recipe("xtalk"))
    pane.set_capture(capture)
    app.processEvents()
    assert not pane.is_details_open()
    height = pane.scope.area().height()
    assert height > pane.height() * 0.65
    if not compact:
        assert pane.split.sizes()[1] == pane.tabs.height()
        bar = pane.tabs.tabBar()
        QTest.mouseClick(bar, Qt.LeftButton, pos=bar.tabRect(pane.tabs.currentIndex()).center())
    else:
        pane.toggle_details()
    app.processEvents()
    assert pane.is_details_open()
    assert pane.show_details(pane.stats) and pane.stats.isVisible()
    pane.show_plot()
    app.processEvents()
    assert not pane.is_details_open() and pane.scope.area().height() == height
    pane.set_plot_focus(True)
    app.processEvents()
    assert pane.scope.area().height() > height
    assert pane.show_details(pane.note)
    app.processEvents()
    assert pane.note.isVisible()
    pane.show_plot()
    pane.set_capture(capture)
    app.processEvents()
    assert not pane.is_details_open() and pane.scope.area().height() == height
    pane.prepare_tools()
    assert {"选择通道…", "放大", "缩小", "保留对比"} <= {a.text() for a in pane.tools_menu.actions()}
    pane.close()
