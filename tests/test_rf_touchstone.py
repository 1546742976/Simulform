"""Touchstone semantics, complete data export and malformed-input tests."""

import json

import numpy as np
import pytest

from simulform.board import DesignError
from simulform.signals.rf import MODELS, parse_pairs, rf_points
from simulform.signals.rf_view import network_capture
from simulform.signals.touchstone import (
    LIMIT,
    Network,
    attach_network,
    from_capture,
    parse_network,
    read_network,
    write_network,
)


def parse(text, filename="test.s1p", cancel=None):
    return parse_network(text.encode("utf-8"), filename, cancel)


def analyze(path, **params):
    model = MODELS["touchstone"]
    return model.run({**model.values(params), "_network": attach_network(path)}, None, None)


def test_v1_two_port_direction_and_units():
    two = parse(
        "\ufeff! Port[1] = 激励\n! Port[2]= RX\n# MHz S RI R 75\n"
        "0 0.2 0 0.3D+0 0 ! continued\n .7 .3 .4 -.2\n1.2 1 .2 3 .4 5 .6 7 .8\n",
        "测试.S2P",
    )
    assert two.labels == ("激励", "RX")
    np.testing.assert_array_equal(two.z0, [75, 75])
    np.testing.assert_array_equal(two.frequency, [0, 1.2e6])
    np.testing.assert_allclose(two.s[0], [[0.2, 0.7 + 0.3j], [0.3, 0.4 - 0.2j]])
    np.testing.assert_allclose(two.s[1], [[1 + 0.2j, 5 + 0.6j], [3 + 0.4j, 7 + 0.8j]])


def test_v1_defaults_trig_db_and_comments():
    net = parse("#\n1 0.1 -90\n2 1 180")
    assert net.z0[0] == 50
    np.testing.assert_allclose(net.frequency, [1e9, 2e9])
    np.testing.assert_allclose(net.s[:, 0, 0], [-0.1j, -1])
    decibels = parse("# kHz S dB R 50\n4 -20 -90\n5 -inf 0")
    assert decibels.frequency[1] == 5000
    np.testing.assert_allclose(decibels.s[:, 0, 0], [-0.1j, 0])
    assert parse_network(b"! \xb5wave\r# Hz S ma R 50\r2 1 0", "test.s1p").frequency[0] == 2


def test_skrf_port_impedance_export_without_a_nominal_r(tmp_path):
    # Some power-wave exports use a trailing R, followed by the real and
    # imaginary Z for every port immediately after each network sample.
    net = parse(
        "# Hz S RI R\n"
        "1 .1 0 .2 0 .3 0 .4 0\n! Port Impedance 37 0 64 0\n"
        "2 .4 0 .3 0 .2 0 .1 0\n! Port Impedance 37 0 64 0\n",
        "ports.s2p",
    )
    np.testing.assert_array_equal(net.z0, [37, 64])
    assert net.s[0, 1, 0] == 0.2
    assert "Port Impedance" in net.notes[0]
    path = write_network(tmp_path / "ports.s2p", net)
    assert "[Reference] 37 64" in path.read_text(encoding="utf-8")
    reloaded = read_network(attach_network(path))
    np.testing.assert_array_equal(reloaded.z0, net.z0)
    np.testing.assert_array_equal(reloaded.s, net.s)


@pytest.mark.parametrize(
    ("ref", "first", "second"),
    [
        ("", "", ""),
        ("", "! Port Impedance 75 0", ""),
        ("", "", "! Port Impedance 75 0"),
        ("", "! Port Impedance 75 0\n! Port Impedance 75 0", ""),
        ("", "! Port Impedance 75 0", "! Port Impedance 65 0"),
        ("", "! Port Impedance 75 1", "! Port Impedance 75 1"),
        ("", "! Port Impedance 75", "! Port Impedance 75"),
        ("50", "! Port Impedance 75 0", "! Port Impedance 75 0"),
    ],
)
def test_impedance_comments_never_hide_missing_or_invalid_references(ref, first, second):
    with pytest.raises(DesignError):
        parse(f"# Hz S RI R {ref}\n1 .1 0\n{first}\n2 .2 0\n{second}")


def test_version_two_information_order_reference_and_noise():
    two = parse(
        "[Version] 2.1\n# kHz S RI R 50\n[Number of Ports] 2\n"
        "[Two-Port Data Order] 12_21\n[Number of Frequencies] 1\n"
        "[Reference] 55\n 65\n[Number of Noise Frequencies] 1\n"
        "[Begin Information]\nmeasured = yes\n[End Information]\n"
        "[Network Data]\n1 .1 0 .2 .1 .3 0 .4 -.1\n"
        "[Noise Data]\n1 2 .4 10 .1\n[End]\n",
        "chip.ts",
    )
    np.testing.assert_allclose(two.s[0], [[0.1, 0.2 + 0.1j], [0.3, 0.4 - 0.1j]])
    np.testing.assert_array_equal(two.z0, [55, 65])
    assert len(two.notes) == 2 and "噪声" in two.notes[-1]
    legacy = parse("# kHz S RI R 50\n2 .1 0 .3 0 .2 .1 .4 -.1\n1 2 .4 10 .1\n", "chip.s2p")
    np.testing.assert_array_equal(legacy.s, two.s)
    assert "噪声" in legacy.notes[-1]


@pytest.mark.parametrize(
    ("form", "row"),
    [
        ("Upper", ".1 1 .2 2 .3 3\n .4 4 .5 5\n .6 6"),
        ("Lower", ".1 1\n .2 2 .4 4\n .3 3 .5 5 .6 6"),
    ],
)
def test_triangular_matrix_transposes_without_conjugation(form, row):
    three = parse(
        "[Version] 2.0\n# Hz S RI R 50\n[Number of Ports] 3\n"
        f"[Number of Frequencies] 1\n[Matrix Format] {form}\n[Network Data]\n1 {row}\n[End]",
        "matrix.ts",
    )
    expected = np.array([[1, 2, 3], [2, 4, 5], [3, 5, 6]]) * (0.1 + 1j)
    np.testing.assert_allclose(three.s[0], expected)


@pytest.mark.parametrize("ports", [1, 2, 3, 4, 5, 8, 10, 16])
def test_full_round_trip_dc_and_all_channels(ports, tmp_path):
    rng = np.random.default_rng(42)
    s = (rng.normal(size=(3, ports, ports)) + 1j * rng.normal(size=(3, ports, ports))) / 20
    src = Network([0, 1, 4], s, np.linspace(30, 80, ports))
    path = write_network(tmp_path / "analysis", src)
    assert path.suffix == f".s{ports}p"
    c = analyze(path, in_port=ports)
    assert len(c.values) == ports**2
    assert c.x[0] == 1 and len(c.x) == 2
    if ports > 9:
        assert f"S{ports},{ports}" in c.values
    data = read_network(attach_network(write_network(tmp_path / "第二轮.ts", c)))
    np.testing.assert_array_equal(src.s, data.s)
    np.testing.assert_array_equal(src.z0, data.z0)
    np.testing.assert_array_equal(src.frequency, data.frequency)


def test_mixed_mode_oriented_reversed_and_single(tmp_path):
    # 1+ to 4+, 2− to 5−, unpaired 3. Make the common/differential leakage nonzero.
    s = np.zeros((1, 5, 5), complex)
    s[0, 3, 0] = 0.8 + 0.1j
    s[0, 4, 1] = 0.4 + 0.3j
    s[0, 2, 2] = 0.03
    raw = Network([1e9], s, [50, 50, 40, 75, 75])
    mixed = raw.mixed([(0, 1), (3, 4)])
    assert mixed.order == ("D1,2", "D4,5", "C1,2", "C4,5", "S3")
    np.testing.assert_array_equal(mixed.z0, [100, 150, 25, 37.5, 40])
    assert mixed.s[0, 1, 0] == pytest.approx(0.6 + 0.2j)
    assert mixed.s[0, 3, 0] == pytest.approx(0.2 - 0.1j)
    reversed_pair = raw.mixed([(1, 0), (3, 4)])
    assert reversed_pair.s[0, 1, 0] == pytest.approx(-0.6 - 0.2j)
    assert reversed_pair.s[0, 1, 2] == pytest.approx(mixed.s[0, 1, 2])
    np.testing.assert_allclose(reversed_pair.single_ended().s, s, atol=1e-15)
    path = write_network(tmp_path / "pair.ts", mixed)
    assert "[Reference] 50 50 40 75 75" in path.read_text("utf-8")
    c = analyze(path)
    assert c.info["smith"]["z0"] == 100
    assert c.values["SDD21"][0] == pytest.approx(0.6 + 0.2j)
    assert c.values["SCD21"][0] == pytest.approx(0.2 - 0.1j)
    np.testing.assert_allclose(from_capture(analyze(path, mode="single")).s, s, atol=1e-15)
    changed = analyze(path, mode="mixed", pairs="2, 1； 4,5", new_ref=60)
    expected = raw.renormalized(60).mixed([(1, 0), (3, 4)])
    np.testing.assert_allclose(from_capture(changed).s, expected.s, atol=1e-15)
    assert changed.info["smith"]["z0"] == 120


def test_custom_mode_order_unequal_references_and_bad_pairs(tmp_path):
    wave = Network([1], np.arange(16).reshape(1, 4, 4) / 100, [50, 60, 50, 60])
    with pytest.raises(DesignError, match="相同"):
        wave.mixed([(0, 1), (2, 3)])
    custom = wave.to_order(["C2,4", "D3,1", "C3,1", "D2,4"])
    read = read_network(attach_network(write_network(tmp_path / "custom.ts", custom)))
    np.testing.assert_array_equal(read.z0, [30, 100, 25, 120])
    np.testing.assert_allclose(read.single_ended().s, wave.s, atol=1e-15)
    with pytest.raises(DesignError):
        wave.to_order(["D1,3", "C1,3", "D2,4", "D4,2"])
    for wrong in ["", "1,2 2,3", "1,1", "1,2,3", "0,1", "1,42"]:
        with pytest.raises(DesignError):
            parse_pairs(wrong, 4)
    assert parse_pairs("1， 3  2,4", 4) == [(0, 2), (1, 3)]


def test_auto_pairing_handles_odd_counts_and_distinguishes_conversion(tmp_path):
    assert parse_pairs(" auto ", 2) == [(0, 1)]
    assert parse_pairs("自动", 5) == [(0, 1), (2, 3)]
    assert parse_pairs("AUTO", 16)[-1] == (14, 15)
    with pytest.raises(DesignError, match="至少需要"):
        parse_pairs("auto", 1)
    for n in (2, 3):
        s = np.zeros((2, n, n), complex)
        s[:, 0, 0] = 0.2
        file = write_network(tmp_path / f"auto.s{n}p", Network([1e6, 1e9], s))
        cap = analyze(file, mode="mixed")
        assert cap.info["rf"]["transfer"] == "SCD11"
        assert "SCD11 · 模式转换衰减" in cap.info["readings"]
        assert cap.info["measurements"]["insertion_loss_db"] == pytest.approx(20)
        assert cap.info["touchstone"]["order"] == ["D1,2", "C1,2"] + (["S3"] if n == 3 else [])
        np.testing.assert_allclose(from_capture(cap).single_ended().s, s, atol=1e-15)


def test_renormalize_through_open_load_and_matched_delays():
    f = np.array([1e8, 2e8, 3.5e8, 5e8])
    s = np.tile([[0, 1], [1, 0]], (len(f), 1, 1))
    thru = Network(f, s)
    # Unequal real references seen through a perfect connection.
    changed = thru.renormalized([25, 100])
    np.testing.assert_allclose(changed.s[0], [[0.6, 0.8], [0.8, -0.6]])
    np.testing.assert_allclose(changed.renormalized(50).s, s, atol=1e-15)
    np.testing.assert_allclose(
        thru.deembed([-0.2e-9, -0.3e-9]).s[:, 1, 0], np.exp(-2j * np.pi * f * 0.5e-9)
    )
    load = Network(f, np.ones((4, 1, 1)))
    np.testing.assert_allclose(load.renormalized(75).s, load.s)
    np.testing.assert_allclose(load.deembed([0.3e-9]).s[:, 0, 0], np.exp(2j * np.pi * f * 0.6e-9))
    with pytest.raises(DesignError):
        thru.deembed([1])
    with pytest.raises(DesignError):
        thru.renormalized(np.array([50, 50 + 1j]))
    with pytest.raises(DesignError):
        load.renormalized(0)


@pytest.mark.parametrize("name", ["s21.s1p", "S12.s1p"])
def test_single_coefficient_has_no_fake_reflection_or_s2p(name, tmp_path):
    path = tmp_path / name
    path.write_text("# GHz S RI R 50\n1 1 0\n2 0 -1\n3 -1 0")
    c = analyze(path, monitor=2e9)
    channel = name[:3].upper()
    assert list(c.values) == [channel]
    assert c.info["measurements"]["group_delay_s"] == pytest.approx(0.25e-9, abs=1e-19)
    assert all(key not in c.info for key in ("smith", "touchstone"))
    assert "vswr" not in rf_points(c) and "passive" not in c.info["checks"]
    with pytest.raises(DesignError):
        write_network(tmp_path / "bad.s2p", c)
    with pytest.raises(DesignError):
        analyze(path, new_ref=75)
    moved = analyze(path, delay_in=100e-12, delay_out=150e-12)
    np.testing.assert_allclose(rf_points(moved)["group_delay_s"], 0, atol=1e-21)
    assert "S11" in analyze(path, role="reflection").values


def test_placeholder_blocks_r_ohm_smith_passivity_and_new_reference(tmp_path):
    path = tmp_path / "measured.s1p"
    path.write_text("! R 50 is a placeholder. Do not renormalize.\n# Hz S RI R 50\n1 .1 .2")
    c = analyze(path)
    assert "smith" not in c.info and "r_ohm" not in rf_points(c)
    assert "passive" not in c.info["checks"]
    assert read_network(attach_network(write_network(tmp_path / "copy", c))).placeholder
    with pytest.raises(DesignError, match="占位"):
        analyze(path, new_ref=75)


def test_json_embedded_attachment_detects_damage_and_reopen_without_file(tmp_path):
    path = tmp_path / "负载.s1p"
    path.write_text("# Hz S RI R 50\n1 .33 0\n")
    packet = json.loads(json.dumps(attach_network(path)))
    path.unlink()
    assert read_network(packet).s[0, 0, 0] == 0.33
    for bad in [
        None,
        {},
        dict(packet, name="../file.s1p"),
        dict(packet, data="??"),
        dict(packet, sha256="0" * 64),
        dict(packet, data=[]),
    ]:
        with pytest.raises(DesignError):
            read_network(bad)
    with pytest.raises(DesignError, match="10 MB"):
        parse_network(b"!" * (LIMIT + 1), "too-big.s1p")


@pytest.mark.parametrize(
    ("payload", "name"),
    [
        ("1 .2 0", "x.s1p"),
        ("# MHz Z RI\n1 .2 0", "x.s1p"),
        ("# GHz S RI R 0\n1 0 0", "x.s1p"),
        ("# GHz S RI R 50 40\n1 0 0", "x.s1p"),
        ("# GHz S RI\n1 .1", "x.s1p"),
        ("# GHz S RI\n1 0 0 2 0 0", "x.s1p"),
        ("# GHz S RI\n1 0 0\n1 0 0", "x.s1p"),
        ("# GHz S RI\n2 0 0\n1 0 0", "x.s1p"),
        ("# GHz S RI\n-1 0 0", "x.s1p"),
        ("# GHz S MA\n1 -1 0", "x.s1p"),
        ("# Hz S RI\n1 nan 0", "x.s1p"),
        ("# Hz S RI\n1 1e500 0", "x.s1p"),
        ("# Hz S RI\n1 -inf 0", "x.s1p"),
        ("# Hz S RI\n1 1 0\n! Port Impedance 50 2", "x.s1p"),
        ("# Hz S RI\n1 1 0\n! Port Impedance 50 0\n2 1 0\n! Port Impedance 51 0", "x.s1p"),
        ("# Hz S RI\n1 0 0", "x.ts"),
        ("# Hz S RI\n1 0 0", "x.s17p"),
        ("# Hz S RI\n1 0 0\x00", "x.s1p"),
        (
            "[Version] 2.0\n# Hz S RI\n[Number of Ports] 2\n[Number of Frequencies] 1\n[Network Data]\n1 0 0 1 0 1 0 0 0\n[End]",
            "x.ts",
        ),
        (
            "[Version] 2.0\n# Hz S RI\n[Number of Ports] 1\n[Number of Frequencies] 1\n[Network Data]\n1 0 0",
            "x.ts",
        ),
        (
            "[Version] 2.0\n# Hz S RI\n[Number of Ports] 1\n[Number of Frequencies] 2\n[Network Data]\n1 0 0\n[End]",
            "x.ts",
        ),
        (
            "[Version] 2.0\n# Hz S RI\n[Number of Ports] 1\n[Number of Frequencies] 1\n[Network Data]\n1 0 0\n[End]\n2 0 0",
            "x.ts",
        ),
    ],
)
def test_bad_input_is_rejected(payload, name):
    with pytest.raises(DesignError):
        parse(payload, name)


def test_cancel_and_dc_only_network():
    n = parse("# Hz S RI\n0 .1 0")
    with pytest.raises(DesignError, match="正频率"):
        network_capture(n, engine="test")
    calls = iter([False, True, False])
    with pytest.raises(DesignError, match="取消"):
        parse("# Hz S RI\n" + "!\n" * 260 + "1 0 0", cancel=lambda: next(calls))
