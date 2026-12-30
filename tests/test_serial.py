from __future__ import annotations

import numpy as np
import pytest

from simulform.board import DesignError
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
