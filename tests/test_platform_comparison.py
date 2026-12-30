"""Platform checks allow adaptive sampling but must catch verdict or unit changes."""

from copy import deepcopy

import pytest

from scripts.compare_platforms import BOARDS, FIELDS, compare


def fixture():
    board = {
        "cases": {name: [dict.fromkeys(FIELDS, n) for n in (0, 1, 2)] for name in BOARDS},
        "runs": 2,
        "platform": "one",
    }
    lab = {
        "samples": {"pwm": 1000},
        "checks": {"pwm": {"overlap": False}},
        "charge_us": [69.31, 138.63],
        "rise_ns": [402, 188],
        "pullup_ns": [84, 186, 398],
        "rms_v": 2.6e-5,
        "motor": {
            k: {"ripple_a": 0.7, "peak_bus_a": 1, "coil_rms_a": 2, "coil_loss_w": 3}
            for k in ("pwm", "threephase")
        },
        "advanced": {
            "pcie_height_v": 0.69,
            "pcie_width_ui": 0.95,
            "mixed_delay_s": 2.55e-10,
            "tm10_hz": {"AD": 2.51e9, "Pro": 2.51e9},
        },
    }
    other = deepcopy((board, lab))
    other[0]["platform"] = "two"
    return {"first": (board, lab), "second": other}


def test_sampling_count_alone_does_not_change_a_verdict():
    records = fixture()
    records["second"][1]["samples"]["pwm"] -= 3
    records["second"][0]["cases"]["AD"][1]["drop_mv"] += 8e-9
    report = compare(records)
    assert report["different_sample_counts"] == {"pwm": [1000, 997]}
    assert report["triggered"] == {"pwm": ["overlap"]}
    assert report["max_drop_difference_mv"]["AD"] == pytest.approx(8e-9)


@pytest.mark.parametrize("field", ["volts", "checks", "coil_rms_a", "mixed_delay_s", "peak_c"])
def test_cross_platform_disagreement_is_not_silently_accepted(field):
    records = fixture()
    board, lab = records["second"]
    if field == "volts":
        board["cases"]["立创旧版"][0][field] += 1
    elif field == "peak_c":
        board["cases"]["内置"][1][field] = None
    elif field == "checks":
        lab[field]["pwm"]["overlap"] = True
    elif field == "mixed_delay_s":
        lab["advanced"][field] *= 1.5
    else:
        lab["motor"]["threephase"][field] *= 1.1
    with pytest.raises(ValueError):
        compare(records)
