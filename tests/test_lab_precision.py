"""Numeric editors must preserve a valid input on either side of a decision boundary."""

import math

import pytest

from simulform.signals.circuit import Analysis, Experiment
from simulform.signals.lab import MODELS, TITLES, recipe, run_lab
from simulform.signals.sweep import parameters
from simulform.signals.waves import fmt, notation, number
from simulform.ui.labinputs import CircuitInputs, ModelInputs


@pytest.mark.parametrize("value,label", [(0, "0"), (1e-7, "100n"), (2.2e3, "2.2k"), (1e6, "1meg")])
def test_engineering_text_is_readable_and_exact(value, label):
    assert notation(value) == label


def test_number_round_trip_at_each_prefix_boundary():
    for power in range(-18, 31, 3):
        point = float(f"1e{power}")
        for value in (math.nextafter(point, 0), point, math.nextafter(point, math.inf)):
            if value <= 1e30:
                for signed in (value, -value):
                    assert number(notation(signed)) == signed
                    assert number(fmt(signed)) == signed


def test_all_model_fields_reopen_at_limits(app):
    for key, model in MODELS.items():
        fields = model.fields
        for attribute in ("lo", "default", "hi"):
            params = {
                name: field.check(getattr(field, attribute))
                for name, field in fields.items()
                if not isinstance(field.default, str)
            }
            editor = ModelInputs(key, model, model.config(params))
            for name, value in params.items():
                shown = editor.values[name].text()
                assert fields[name].check(shown) == value, (key, name, attribute, shown)
            editor.deleteLater()


def test_unedited_experiments_keep_numeric_values(app):
    for key in TITLES:
        data = recipe(key)
        cfg = data["config"]
        if data["type"] == "circuit":
            editor = CircuitInputs(Experiment.from_data(cfg))
        else:
            editor = ModelInputs(key, MODELS[key], cfg)
        assert editor.data(cfg["name"]) == data, key
        editor.deleteLater()


@pytest.mark.parametrize(
    ("key", "name", "metric", "check", "sign"),
    [
        ("usb", "min_height", "eye_height_v", "height", 1),
        ("dipole", "match_db", "s11_db", "matching", -1),
    ],
)
def test_instrument_limits_do_not_flip_on_import(app, key, name, metric, check, sign):
    data = recipe(key)
    limit = sign * run_lab(data).info["measurements"][metric]
    cfg = data["config"]
    for value in (limit, math.nextafter(limit, math.inf)):
        cfg["params"][name] = value
        before = run_lab(data).info["checks"][check]
        editor = ModelInputs(key, MODELS[key], cfg)
        loaded = editor.data(cfg["name"])
        assert loaded["config"]["params"][name] == value
        assert run_lab(loaded).info["checks"][check] == before
        editor.deleteLater()


def test_editing_another_setting_preserves_speed_grade(app):
    key = "i2c"
    rate = math.nextafter(100000.0, math.inf)
    config = MODELS[key].config({"rate": rate, "cap": 50e-9})
    editor = ModelInputs(key, MODELS[key], config)
    editor.values["pullup"].setText("2.2 kΩ")
    params = editor.data(config["name"])["config"]["params"]
    assert (params["rate"], params["cap"], params["pullup"]) == (rate, 50e-9, 2200)
    editor.deleteLater()


def test_ac_endpoints_remain_distinct_in_editor_and_deck(app):
    lo = 1e6
    hi = math.nextafter(lo, math.inf)
    analysis = Analysis(kind="ac", start_hz=lo, end_hz=hi)
    exp = Experiment("探头", "V1 A 0 @source\nR1 A 0 1k", ["V(A)"], analysis)
    view = CircuitInputs(exp)
    saved = Experiment.from_data(view.data(exp.name)["config"])
    assert saved.analysis == analysis
    assert list(map(float, saved.analysis.encode().split()[-2:])) == [lo, hi]
    view.deleteLater()


def test_sweep_suggestions_keep_original_setting():
    assert parameters(recipe("rlc"))["R1"].suggestion() == "2.35, 4.7, 7.05"
    assert parameters(recipe("usb"))["edge"].suggestion() == "250p, 500p, 750p"
    for key, field, value in [
        ("usb", "min_height", 0.7854245286726214),
        ("dipole", "match_db", 8.600743742281239),
        ("i2c", "cap", 5e-8),
    ]:
        data = recipe(key)
        data["config"]["params"][field] = value
        variable = parameters(data)[field]
        cases = variable.vary(data, variable.suggestion())
        assert value in [case.value for case in cases]


@pytest.mark.parametrize(
    "text", ["50 kHz, 100 kHz, 150 kHz", "50 kHz 100kHz 150k", "50k；100 kHz，150000 Hz"]
)
def test_sweep_allows_spaces_before_units(text):
    data = recipe("i2c")
    cases = parameters(data)["rate"].vary(data, text)
    assert [case.value for case in cases] == [50000, 100000, 150000]


def test_distinguish_adjacent_sweep_values_and_saved_titles(app):
    from simulform.ui.sweep import SweepDialog

    data = recipe("i2c")
    values = [math.nextafter(1e5, 0), 1e5, math.nextafter(1e5, math.inf)]
    data["config"]["params"]["rate"] = values[-1]
    dialog = SweepDialog(None, data)
    dialog.parameter.setCurrentIndex(dialog.parameter.findData("rate"))
    p = dialog.variable
    assert p.spec.check(p.show(p.value)) == p.value
    assert p.show(p.value) in dialog.setting.toolTip()
    dialog.values.setText(", ".join(map(str, values)))
    assert dialog.values.text() == dialog.values.toolTip()
    cases = p.vary(data, dialog.values.text())
    assert [p.spec.check(case.label) for case in cases] == values
    assert len({case.data["config"]["name"] for case in cases}) == 3
    for case in cases:
        case.error = "未运行"
    dialog.cases = cases
    dialog.display()
    for col, case in enumerate(cases, 1):
        header = dialog.results.horizontalHeaderItem(col)
        assert case.label in header.text() == header.toolTip()
        assert (
            dialog.results.horizontalHeader().minimumSectionSize()
            > dialog.fontMetrics().horizontalAdvance(header.text())
        )
    dialog.deleteLater()


def test_long_inputs_wrap_and_keep_current_value_in_tooltip(app):
    from PySide6.QtWidgets import QStyle, QStyleOptionFrame

    model = MODELS["i2c"]
    config = model.config({"rate": math.nextafter(100000, math.inf)})
    editor = ModelInputs("i2c", model, config)
    editor.resize(291, 520)
    editor.show()
    try:
        app.processEvents()
        rate = editor.values["rate"]
        option = QStyleOptionFrame()
        rate.initStyleOption(option)
        rect = rate.style().subElementRect(QStyle.SE_LineEditContents, option, rate)
        assert rate.fontMetrics().horizontalAdvance(rate.text()) + 4 <= rect.width()
        assert rate.text() in rate.toolTip()
        rate.setText("150 kHz")
        assert "150 kHz" in rate.toolTip()
        assert editor.data(config["name"])["config"]["params"]["rate"] == 150000
    finally:
        editor.close()


def test_sweep_edit_reflows_without_losing_focus_or_values(app):
    from simulform.ui.sweep import SweepDialog

    dialog = SweepDialog(None, recipe("i2c"))
    dialog.resize(765, 590)
    dialog.show()
    dialog.activateWindow()
    dialog.values.setFocus()
    text = "99999.99999999999, 100000, 100000.00000000001"
    try:
        app.processEvents()
        assert not dialog.values_below
        dialog.values.setText(text)
        dialog.values.setSelection(3, 9)
        for width, below in ((765, True), (1240, False), (765, True)):
            dialog.resize(width, 590)
            app.processEvents()
            assert dialog.values_below is below
            assert dialog.values.hasFocus() and dialog.values.isVisible()
            assert dialog.values.text() == text and dialog.values.selectedText() == text[3:12]
            assert dialog.values.width() > dialog.values.fontMetrics().horizontalAdvance(text) + 35
        dialog.values.clear()
        app.processEvents()
        assert not dialog.values_below
    finally:
        dialog.close()
