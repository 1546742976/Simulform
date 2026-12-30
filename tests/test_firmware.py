"""Check that the firmware receives the solved voltage, including negative controls."""

import math
from pathlib import Path

import numpy as np
import pytest

from simulform.board import DesignError
from simulform.firmware.images import FE, STM, TARGETS, attach_elf, firmware, read_elf
from simulform.firmware.plant import RCNode
from simulform.firmware.renode import read_timeline
from simulform.project import Project
from simulform.signals.lab import recipe, run_lab


def solve(part, **changes):
    data = recipe(part)
    data["config"]["params"].update(changes)
    return run_lab(data)


@pytest.mark.parametrize("part", list(TARGETS))
def test_live_rc_loop(part, tmp_path):
    base = solve(part)
    fine = solve(part, dt=250e-9)
    big = solve(part, c=200e-9)
    broken = solve(part, feedback="open")
    assert len({c.info["firmware"]["sha256"] for c in [base, big, fine, broken]}) == 1
    for trace in (base, fine, big):
        m = trace.info["measurements"]
        assert all(trace.info["checks"].values())
        assert m["charge_s"] == pytest.approx(m["tau_s"] * math.log(2), abs=1e-13)
        assert 0 <= m["input_delay_s"] <= m["step_s"]
        assert 0 < m["response_s"] < 1e-6
        assert m["cycles"] >= 2
        assert trace.events[0]["action"] == "复位"
        assert sum(e["action"] == "进入中断" for e in trace.events) == m["interrupts"]
        hit = next(e for e in trace.events if e["action"] == "越过高门限")
        assert hit["node_v"] == pytest.approx(1.65, abs=1e-6)
        assert trace.info["focus"][0] < trace.info["focus"][1]
        assert np.max(np.abs(trace.values["I(R)"])) == pytest.approx(3.3e-3)
    assert base.info["measurements"]["pulse_s"] == pytest.approx(
        fine.info["measurements"]["pulse_s"], abs=5.1e-7
    )
    assert big.info["measurements"]["pulse_s"] > base.info["measurements"]["pulse_s"] * 1.9
    assert not broken.info["checks"]["feedback"] and broken.info["measurements"]["cycles"] == 0
    assert not np.any(broken.values["V(IN)"]) and broken.values["V(C)"][-1] > 3.25
    assert broken.export(tmp_path / "open").is_file()


def test_live_gate_and_elf_guardrails(tmp_path):
    stm = Path("examples/firmware/stm32f407.elf")
    packet = attach_elf(stm, STM)
    p = Project.create()
    d = recipe("stm32f407")
    d["firmware"] = packet
    p.analysis["experiments"] = [d]
    f = tmp_path / "嵌入测试.sform"
    p.save(f)
    c = run_lab(Project.load(f).analysis["experiments"][0])
    assert c.info["checks"]["feedback"]
    assert c.info["firmware"]["sha256"] == STM.digest
    with pytest.raises(DesignError, match="架构"):
        read_elf(stm.read_bytes(), FE)
    with pytest.raises(DesignError, match="校验值"):
        firmware(STM, dict(packet, sha256="wrong"))
    for b in [b"", stm.read_bytes()[:512], b"not an elf"]:
        with pytest.raises(DesignError):
            read_elf(b, STM)
    with pytest.raises(DesignError, match="低门限"):
        solve("fe310", low=60)
    with pytest.raises(DesignError, match="取消"):
        run_lab(recipe("fe310"), cancel=lambda: True)
    assert not solve("fe310", dt=30e-6).info["checks"]["sampling"]
    old = f.read_bytes()
    p.analysis["extra"] = "x" * 17000000
    with pytest.raises(DesignError, match="16 MB"):
        p.save(f)
    assert f.read_bytes() == old


def test_firmware_signal_path():
    p = Project.create()
    d = recipe("stm32f407")
    d["routes"] = {"RC": dict(source="U1.8", destination="J4.4")}
    c = run_lab(d, p)
    assert c.info["measurements"]["tau_s"] > 1e-4
    assert c.info["routes"]["RC"]["net"] == "SDA"
    assert all(c.info["checks"].values())


def test_short_pulse_before_sync_is_visible():
    # Rise and fall in one synchronization window. Never manufacture an interrupt.
    p = RCNode(1, 0.3, 0.5, True)
    p.drive(0, True, False)
    p.drive(2, False, False)
    assert p.sample(10) is None and p.missed == 2
    assert [c for t, c, v in p.log].count("cross") == 2
    with pytest.raises(ValueError):
        p.advance(8)


def test_bad_external_clock(tmp_path):
    f = tmp_path / "timeline.txt"
    for record in ("", "0 reset 0\n9 out 1\n4 in 1\ndone 32 1 1", "0 reset 0\ndone 31 0 0"):
        f.write_text(record, encoding="ascii")
        with pytest.raises(DesignError):
            read_timeline(f, 32, "")


@pytest.mark.parametrize("first", list(TARGETS))
@pytest.mark.parametrize("second", list(TARGETS))
def test_pair_barrier(first, second):
    for dt in (500e-9, 250e-9):
        c = solve("pair", a=first, b=second, dt=dt)
        assert all(c.info["checks"].values())
        m = c.info["measurements"]
        got = m["ab"]["input_s"]
        assert got == m["ba"]["input_s"]
        last = max(e["time_s"] for e in c.events if e["time_s"] <= got and e["action"] == "越过高门限")
        assert 0 <= got - last <= dt + 1e-12
        assert m["ab"]["receiver_cycles"] >= 2 and m["ba"]["receiver_cycles"] >= 2
        assert np.array_equal(c.values["V(A_IN)"], c.values["V(B_IN)"])
        assert all(a["time_s"] <= b["time_s"] for a, b in zip(c.events, c.events[1:], strict=False))
        assert c.info["images"]["A"]["sha256"] == TARGETS[first].digest


def test_pair_break_and_race(tmp_path):
    c = solve("pair", gate="direct")
    q = c.info["measurements"]
    assert q["ab"]["receiver_cycles"] == 0 and q["ba"]["receiver_cycles"] == 1
    assert not c.info["checks"]["ab"]
    assert max(c.values["V(C_AB)"]) < 1.65
    for bad in ("ab", "ba", "both"):
        c = solve("pair", open=bad)
        for key in ("ab", "ba"):
            assert c.info["checks"][key] == (bad not in (key, "both"))
    assert c.export(tmp_path / "pair").is_file()
    normal = solve("pair")
    slowed = solve("pair", c_ab=200e-9)
    for tag in ("ab", "ba"):
        assert (
            slowed.info["measurements"][tag]["sender_pulse_s"]
            > 1.9 * normal.info["measurements"][tag]["sender_pulse_s"]
        )


def test_engine_archive_rejects_modified_or_foreign(tmp_path, monkeypatch):
    import hashlib

    from simulform.firmware import packages

    monkeypatch.setattr(packages, "root_dir", lambda: tmp_path)
    f = tmp_path / "install.zip"
    f.write_bytes(b"bad")
    with pytest.raises(DesignError, match="校验"):
        packages.install(f)
    assert not list((tmp_path / "engines").iterdir())
    monkeypatch.setattr(
        packages, "ARCHIVES", {hashlib.sha256(f.read_bytes()).hexdigest(): ("foreign", "example", "zip")}
    )
    with pytest.raises(DesignError, match="系统不匹配"):
        packages.install(f)


@pytest.mark.external
@pytest.mark.parametrize("part", ["esp32", "esp32c3"])
def test_pic_worker_rc_and_cache_budget(part):
    import os

    if os.environ.get("SIMULFORM_TEST_PICSIMLAB") != "1":
        pytest.skip("Set SIMULFORM_TEST_PICSIMLAB=1 with PICSimLab 0.9.3 available")
    live = solve(part, backend="picsimlab")
    dis = solve(part, backend="picsimlab", feedback="open")
    m = live.info["measurements"]
    assert m["tb_size_mib"] == 16
    assert m["charge_s"] == pytest.approx(100.0e-6 * math.log(2), abs=1.0e-10)
    assert m["cycles"] > 0 and all(live.info["checks"].values())
    assert not dis.info["checks"]["feedback"] and dis.info["measurements"]["cycles"] == 0
