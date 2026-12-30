from __future__ import annotations

import numpy as np
import pytest

from simulform.board import DesignError
from simulform.project import Project
from simulform.signals.can import checksum, encode_frame, parse_frame
from simulform.signals.lab import recipe, run_lab
from simulform.signals.ngspice import find_engine
from simulform.signals.serial import msb


def run(key, **params):
    try:
        find_engine()
    except DesignError:
        pytest.skip("requires ngspice")
    model = recipe(key)
    model["config"]["params"].update(params)
    return run_lab(model)


def test_can_frame_bits():
    assert checksum([b for v in b"123456789" for b in msb(v)]) == 0x059E
    for ident, payload in [(0, b""), (0x123, b"\xa5\x3c"), (0x7FF, b"\xff" * 8), (1, b"\x00" * 8)]:
        bits, ack = encode_frame(ident, payload)
        v = parse_frame(bits)
        assert v["crc"] and not v["valid"] and not v["ack"]
        bits[ack] = 0
        ok = parse_frame(bits)
        assert ok["valid"] and ok["id"] == ident and ok["decoded"] == list(payload)
        bits[0] = 1
        assert not parse_frame(bits)["valid"]
    sample, ack = encode_frame(0x123, b"\xa5\x3c")
    sample[ack] = 0
    sample[20] ^= 1
    assert not parse_frame(sample)["valid"]


@pytest.mark.parametrize(
    "r,want,rise,elec",
    [(4700, 398.23, False, False), (2200, 186.405, True, True), (220, 18.64, True, False)],
)
def test_i2c_pullup_and_sink(tmp_path, r, want, rise, elec):
    c = run("i2c", pullup=r)
    assert c.info["checks"]["data"]
    assert c.info["checks"]["rise"] is rise and c.info["checks"]["electrical"] is elec
    m = c.info["measurements"]
    assert m["rise_s"] * 1.0e9 == pytest.approx(want, rel=0.005)
    assert m["sink_a"] == pytest.approx(3.3 / (r + 30.0), rel=0.001)
    assert len(c.events) == 18 and c.events[-1]["slot"] == "ACK"
    if r == 2200:
        assert c.export(tmp_path).exists()
        bad = run("i2c", pullup=r, ack="no")
        assert not bad.info["checks"]["data"]


def routed_bus(line, **params):
    try:
        find_engine()
    except DesignError:
        pytest.skip("requires ngspice")
    pads = {"SCL": ("U1.7", "J4.3"), "SDA": ("U1.8", "J4.4")}
    source, destination = pads[line]
    experiment = recipe("i2c")
    experiment["config"]["params"].update(params)
    experiment["routes"] = {line: {"source": source, "destination": destination, "reference": "GND"}}
    return run_lab(experiment, Project.create())


@pytest.mark.parametrize("line", ["SCL", "SDA"])
def test_i2c_pullup_peak_checks_each_line_independently(line, tmp_path):
    c = routed_bus(line, pullup=1100)
    other = "SDA" if line == "SCL" else "SCL"
    peak = max(c.values[f"I(R{line})"])
    assert peak > 0.003 > max(c.values[f"I(R{other})"])
    assert c.info["checks"]["data"] and c.info["checks"]["timing"]
    assert not c.info["checks"]["sink"] and not c.info["checks"]["electrical"]
    m = c.info["measurements"]
    assert m["sink_a"] == peak == m[line]["sink_a"]
    assert m[other]["sink_a"] == max(c.values[f"I(R{other})"])
    readings = c.info["readings"]
    assert "未通过" in readings[f"{line} · 低电平 / 上拉峰值"]
    assert "未通过" not in readings[f"{other} · 低电平 / 上拉峰值"]
    report = c.export(tmp_path).read_text("utf-8")
    assert f"{line} · 低电平 / 上拉峰值" in report
    assert readings[f"{line} · 低电平 / 上拉峰值"] in report


@pytest.mark.parametrize("line", ["SCL", "SDA"])
def test_i2c_low_level_is_not_the_ringing_undershoot(line):
    c = routed_bus(line, pullup=220, ron=20, cap=15e-12, vol=0.25, iol=0.03)
    assert c.values[f"V({line})"].min() < 0.1
    m = c.info["measurements"]
    assert m["vol_v"] == pytest.approx(3.3 * 20 / 240, abs=1e-4)
    for key in ("SCL", "SDA"):
        assert m[key]["vol_v"] == pytest.approx(0.275, abs=1e-4)
    assert m["sink_a"] < 0.03 and c.info["checks"]["data"]
    assert not c.info["checks"]["sink"] and not c.info["checks"]["electrical"]


@pytest.mark.parametrize(
    "line,addr,payload,limit,worst",
    [("SDA", 127, "FF", 0.54, 0.5958), ("SCL", 80, "A5", 0.47, 0.4947)],
)
def test_i2c_samples_all_intended_lows_even_if_receiver_misses_edges(line, addr, payload, limit, worst):
    c = routed_bus(line, address=addr, data=payload, pullup=2200, cap=2e-9, ron=260, vol=limit, iol=0.01)
    other = "SDA" if line == "SCL" else "SCL"
    m = c.info["measurements"]
    assert m[line]["vol_v"] == pytest.approx(worst, abs=0.001)
    assert m[line]["vol_v"] > limit > m[other]["vol_v"]
    assert not c.info["checks"]["sink"] and not c.info["checks"]["timing"]


@pytest.mark.parametrize("line", ["SDA", "SCL"])
def test_i2c_reports_low_interval_separately_from_pullup_transients(line):
    c = routed_bus(line, pullup=220, ron=20, cap=15e-12, vol=0.4, iol=0.014)
    m = c.info["measurements"][line]
    assert m["low_pullup_a"] == pytest.approx(0.01375, abs=1e-5)
    assert m["sink_a"] > 0.014 > m["low_pullup_a"]
    assert not c.info["checks"]["sink"]
    assert c.info["checks"]["data"]


def test_i2c_clock_that_never_reaches_low_is_not_a_valid_frame(tmp_path):
    c = run("i2c", pullup=2200, ron=1200)
    assert c.values["V(SCL)"].min() > 3.3 * 0.3
    assert c.values["V(SCL)"].max() > 3.3 * 0.7
    assert not any(c.info["checks"].values())
    assert c.info["measurements"]["decoded"] == [None, None]
    assert "时钟" in c.info["readings"]["时钟与数据建立"]
    assert "未通过" in c.export(tmp_path).read_text("utf-8")


@pytest.mark.parametrize("rate,cap", [(100000, 2.2e-9), (400000, 550e-12)])
def test_i2c_missing_first_clock_does_not_shift_subsequent_slots(rate, cap):
    c = run("i2c", rate=rate, pullup=2200, ron=898, cap=cap)
    assert len(c.events) == 17 and c.events[0]["slot"] == "6"
    assert c.events[-1]["slot"] == "ACK"
    assert c.info["measurements"]["decoded"] == [None, 0xA5]
    assert not c.info["checks"]["data"] and not c.info["checks"]["timing"]


def test_i2c_electrical_limits_do_not_depend_on_ack_or_payload():
    c = run("i2c", pullup=2200, ack="no", data="FF 00 FF", address=127)
    assert c.info["measurements"]["decoded"] == [254, 255, 0, 255]
    assert len(c.events) == 36
    assert c.info["checks"]["electrical"] and not c.info["checks"]["data"]
    assert c.info["measurements"]["vol_v"] == pytest.approx(3.3 * 30 / 2230, abs=1e-5)


def test_uart_and_spi_clock_and_modes():
    good = run("uart")
    assert good.info["measurements"]["decoded"] == [0xA5, 0x3C]
    assert good.info["checks"]["electrical"]
    bad = run("uart", rxrate=100000)
    assert not bad.info["checks"]["data"]
    for mode in range(4):
        q = run("spi", mode=str(mode), receive_mode=str(mode))
        assert all(q.info["checks"].values()) and q.info["measurements"]["samples"] == 16
    late = run("spi", setup=120e-9)
    assert late.info["checks"]["data"] and not late.info["checks"]["electrical"]
    assert not run("spi", receive_mode="1").info["checks"]["data"]


@pytest.mark.parametrize("mode", ["0", "1", "2", "3"])
def test_spi_complete_clock_levels_are_independent_of_payload(mode):
    c = run("spi", mode=mode, receive_mode=mode, clock_cap=2.5e-9)
    assert c.info["checks"]["data"] and c.info["measurements"]["decoded"] == [0xA5, 0x3C]
    assert not c.info["checks"]["electrical"] and not c.info["checks"]["clock_levels"]
    if mode in ("0", "1"):
        assert max(c.values["V(SCK)"]) < 0.7 * 3.3
    else:
        assert min(c.values["V(SCK)"]) > 0.3 * 3.3


def test_spi_checks_first_clock_pulse_and_cs_release():
    clock = run("spi", clock_cap=2.2e-9)
    assert max(clock.values["V(SCK)"]) > 0.7 * 3.3
    assert clock.info["measurements"]["worst_clock_high_v"] < 0.7 * 3.3
    assert clock.info["checks"]["data"] and not clock.info["checks"]["clock_levels"]
    selected = run("spi", data="00", cap=5.2e-9, mode="1", receive_mode="1")
    assert selected.info["checks"]["data"] and selected.info["checks"]["clock_levels"]
    assert selected.values["V(CS)"][-1] < 0.7 * 3.3
    assert not selected.info["checks"]["chip_select"]
    assert not selected.info["checks"]["electrical"]


@pytest.mark.parametrize(
    ("length", "speed", "sample", "received"),
    [
        (100, 1e6, 80, False),  # 1 µs round trip exceeds the 800 ns sample point
        (100, 5e5, 80, True),
        (70, 1e6, 55, False),
        (70, 1e6, 80, True),
    ],
)
def test_can_ack_must_return_to_the_sender(length, speed, sample, received):
    c = run("can", length=length, rate=speed, rxrate=speed, sample=sample)
    m = c.info["measurements"]
    _, slot = encode_frame(0x123, b"\xa5\x3c")
    tx_sample = (2 + slot + sample / 100) / speed
    assert m["tx_ack_time_s"] == pytest.approx(tx_sample, abs=1e-15)
    assert m["tx_ack_v"] == pytest.approx(np.interp(tx_sample, c.x, c.values["V(NEAR)"]), abs=1e-9)
    assert m["rx_ack_v"] == pytest.approx(c.events[slot]["diff_v"])
    assert m["tx_ack_v"] == c.events[slot]["tx_ack_v"]
    assert m["rx_ack_v"] > 0.9 and m["rx_ack"] and m["crc"]
    assert m["tx_ack"] is received and m["valid"] is received
    assert c.info["checks"]["ack"] is received and c.info["checks"]["data"] is received
    if not received:
        assert "发送端采样时未收到" in m["error"]


@pytest.mark.parametrize("key", ["rs485", "can"])
def test_differential_fixture_and_limits(key, tmp_path):
    a = run(key)
    b = run(key, precision="cable_fine", steps=240)
    assert a.info["checks"]["data"] and b.info["checks"]["data"]
    for name in ("max_v", "min_v"):
        assert abs(a.info["measurements"][name] - b.info["measurements"][name]) < 0.012
    assert abs(a.events[0]["time_s"] - b.events[0]["time_s"]) < 1e-9
    assert np.isfinite(a.values["I(Ra)"]).all()
    assert (a.export(tmp_path)).exists()
    if key == "rs485":
        open_end = run(key, far=0)
        assert open_end.info["measurements"]["overshoot_v"] > a.info["measurements"]["overshoot_v"] + 1.0
        longer = run(key, length=30)
        assert (
            longer.info["measurements"]["propagation_s"] - a.info["measurements"]["propagation_s"]
        ) == pytest.approx(100e-9, abs=2e-9)
    else:
        no_ack = run("can", ack="no").info
        assert no_ack["checks"]["crc"] and not no_ack["checks"]["ack"] and not no_ack["checks"]["data"]
        assert not run("can", rxrate=465000).info["checks"]["data"]
