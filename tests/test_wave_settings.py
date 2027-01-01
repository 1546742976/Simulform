"""Waveform assumptions, native SI conversion and compact keyboard flow."""

from dataclasses import FrozenInstanceError, replace
from decimal import localcontext

import pytest
from PySide6.QtCore import Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QDialog

from simulform.signals.pointwaves import Settings
from simulform.ui.wave_settings import SettingsDialog


@pytest.fixture
def dialog(app):
    view = SettingsDialog(None, Settings())
    view.show()
    app.processEvents()
    yield view
    view.close()


def test_defaults_and_custom_units(dialog, app):
    assert dialog.capacitance.text() == "10"
    assert dialog.rise.placeholderText() == "自动" and not dialog.rise.text()
    assert dialog.edge.text() == "100"
    assert dialog.load.currentData() == "open" and not dialog.receiver.isVisible()
    dialog.load.setCurrentIndex(1)
    app.processEvents()
    assert dialog.receiver.isVisible()
    dialog.capacitance.setText("0")
    dialog.rise.setText("1.25")
    dialog.voltage.setText("1800 mV")
    dialog.edge.setText("0.12345678912345678 ns")
    dialog.driver.setText("50.500000000001")
    dialog.receiver.setText("2.5 kΩ")
    dialog.receiver.setFocus()
    QTest.keyClick(dialog.receiver, Qt.Key_Return)
    assert dialog.result() == QDialog.Accepted
    assert dialog.settings == Settings(0, 1.25e-9, 1.8, 1.2345678912345678e-10, 50.500000000001, 2500)
    with pytest.raises(FrozenInstanceError):
        dialog.settings.voltage = 9


@pytest.mark.parametrize(
    "given",
    [
        Settings(0, 1e-15, 0.01, 1e-13, 0.01, 0.001),
        Settings(100, 1e6, 100, 1e-5, 1e5, 1e9),
        Settings(1.2345678912345678e-7, 1.2345678912345678e-12, 3.3, 8.111111111111111e-11),
        Settings(5e-324, 1.0000000000000003e-15, 2.718281828459045, 1.0000000000000003e-13),
    ],
)
def test_precision_and_solver_limits_round_trip(app, given):
    with localcontext() as ctx:
        ctx.prec = 6
        dialog = SettingsDialog(None, given)
        dialog.accept()
    assert dialog.result() == QDialog.Accepted
    assert dialog.settings == given and dialog.settings is not given


@pytest.mark.parametrize(
    "field,text",
    [
        ("capacitance", "-1"),
        ("capacitance", "100000001"),
        ("rise", "0"),
        ("rise", "1.1e15"),
        ("voltage", "0.009"),
        ("voltage", "101"),
        ("edge", "0.099"),
        ("edge", "1.1e7"),
        ("driver", "0"),
        ("driver", "100001"),
        ("receiver", "0.0009"),
        ("receiver", "1000000001"),
        ("edge", "15 Ω"),
        ("driver", "nan"),
        ("capacitance", "1e-500"),
    ],
)
def test_invalid_field_stays_editable_without_partial_apply(dialog, field, text):
    initial = dialog.settings
    dialog.load.setCurrentIndex(1)
    editor = getattr(dialog, field)
    editor.setText(text)
    dialog.accept()
    assert dialog.isVisible() and dialog.error.isVisible()
    assert editor.title in dialog.error.text() and editor.selectedText() == text
    assert dialog.settings is initial


def test_reset_cancel_and_hidden_receiver(app):
    given = Settings(30e-6, 1e-10, 3.3, 4e-11, 22, 51)
    dialog = SettingsDialog(None, given)
    dialog.reset.click()
    assert not dialog.rise.text() and dialog.load.currentData() == "open"
    dialog.reject()
    assert dialog.settings is given
    dialog = SettingsDialog(None, given)
    dialog.receiver.setText("invalid")
    dialog.load.setCurrentIndex(0)
    dialog.rise.clear()
    dialog.accept()
    assert dialog.settings == replace(given, rise_s=None, receiver_ohm=None)


def test_compact_window_keeps_apply_and_invalid_field_in_view(dialog, app):
    dialog.resize(325, 314)
    dialog.load.setCurrentIndex(1)
    app.processEvents()
    dialog.receiver.setText("0")
    dialog.apply.click()
    app.processEvents()
    viewport = dialog.scroll.viewport()
    centre = dialog.receiver.mapTo(viewport, dialog.receiver.rect().center())
    assert viewport.rect().contains(centre)
    assert not dialog.scroll.horizontalScrollBar().maximum()
    assert dialog.scroll.verticalScrollBar().maximum()
    assert dialog.rect().contains(dialog.apply.mapTo(dialog, dialog.apply.rect().center()))
