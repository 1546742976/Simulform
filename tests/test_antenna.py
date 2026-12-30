"""Antenna physics and PCB import checks. External FDTD is explicitly opt-in."""

import json
import math
import os
from dataclasses import replace
from pathlib import Path

import numpy as np
import pytest
from scipy.constants import c
from scipy.special import roots_legendre
from shapely import box

from simulform.board import DesignError
from simulform.importer import read_board
from simulform.project import Project
from simulform.signals.antenna import MODELS, _matched_band
from simulform.signals.antenna_math import array_pattern
from simulform.signals.openems import check_result
from simulform.signals.touchstone import parse_network

EXAMPLES = Path(__file__).resolve().parents[1] / "examples/antenna"


def run(key, project=None, cancel=None, **changes):
    model = MODELS[key]
    return model.run(model.values(changes), project, cancel)


def test_short_and_half_wave_dipole():
    half = run("dipole")
    m = half.info["measurements"]
    assert half.axis == "angle" and len(half.x) == 361
    assert m["input_r_ohm"] == pytest.approx(73.08, abs=0.02)
    assert m["input_x_ohm"] == pytest.approx(42.5, abs=0.05)
    assert m["directivity_dbi"] == pytest.approx(2.151, abs=0.001)
    assert m["e_width_deg"] == pytest.approx(78.08, abs=0.05)
    assert m["h_width_deg"] is None
    assert np.ptp(half.values["H"]) < 1e-10
    assert half.values["E"][90] < -100 and half.values["E"][0] == half.values["E"][360]
    assert not half.info["checks"]["matching"]
    short = run("dipole", element="short")
    sm = short.info["measurements"]
    assert sm["directivity_dbi"] == pytest.approx(10 * math.log10(1.5), abs=0.005)
    assert sm["radiation_r_ohm"] == pytest.approx(20 * math.pi**2 * 0.05**2, rel=0.005)
    assert sm["input_x_ohm"] < 0
    z = run("dipole", element="custom", length=149.896229)
    np.testing.assert_allclose(half.values["E"], z.values["E"], atol=1e-12, rtol=1e-12)
    assert run("dipole", element="custom", length=143.8).info["checks"]["matching"]


def test_gain_budget_and_port_roundtrip(tmp_path):
    a = run("dipole", loss=73.079, metric="realized", z0=75)
    m = a.info["measurements"]
    assert m["radiation_efficiency"] == pytest.approx(0.5, abs=1e-5)
    assert m["gain_dbi"] == pytest.approx(m["directivity_dbi"] - 10 * math.log10(2), abs=1e-5)
    assert m["realized_gain_dbi"] == pytest.approx(a.values["E"][0])
    assert m["realized_gain_dbi"] == pytest.approx(
        m["gain_dbi"] + 10 * math.log10(1 - 10 ** (m["s11_db"] / 10))
    )
    p = a.info["port"]
    g = complex(p["s11_re"][200], p["s11_im"][200])
    assert p["z0_ohm"] * (1 + g) / (1 - g) == pytest.approx(complex(m["input_r_ohm"], m["input_x_ohm"]))
    a.info["title"] = "振子"
    assert a.export(tmp_path).is_file()
    data = json.loads((tmp_path / "capture.json").read_text("utf8"))
    assert data["info"]["port"] == p
    network = parse_network((tmp_path / "network.s1p").read_bytes(), "network.s1p")
    np.testing.assert_array_equal(network.z0, [75.0])
    np.testing.assert_array_equal(network.frequency, p["frequency_hz"])
    np.testing.assert_allclose(
        network.s[:, 0, 0], np.asarray(p["s11_re"]) + 1j * np.asarray(p["s11_im"]), atol=1e-14
    )
    for output in ("polar.svg", "impedance.svg", "port.csv", "port.svg"):
        assert (tmp_path / output).stat().st_size > 0


def test_matching_bandwidth_uses_the_dip_containing_the_minimum():
    f = np.arange(1.0, 7.0)
    gamma = np.array([0.4, 0.1j, 0.4, 0.1, 0.0, 0.4], complex)
    target = -20 * math.log10(0.2)
    band = _matched_band(f, gamma, 4, target)
    assert band["low_hz"] == pytest.approx(4 - 1 / 3)
    assert band["high_hz"] == pytest.approx(5.5)
    assert not band["clipped"]
    clipped = _matched_band(f[:-1], gamma[:-1], 4, target)
    assert clipped["high_hz"] == 5 and clipped["clipped"]
    assert _matched_band(f[:3], gamma[:3], 1, 50) is None
    patch = run("patch", observe="fixed", hz=2.45e9)
    assert not patch.info["checks"]["matching"]
    m = patch.info["measurements"]
    assert m["matched_band"]["low_hz"] < m["min_s11_hz"] < m["matched_band"]["high_hz"]


def test_array_beam_and_sphere_integral():
    a = run("array", count=6, scan=30, spacing=0.5)
    m = a.info["measurements"]
    assert a.info["checks"]["no_grating_lobes"]
    assert m["phase_deg"] == pytest.approx(-90)
    assert a.values["H"][30] == pytest.approx(a.values["H"].max())
    assert a.values["H"][150] == pytest.approx(a.values["H"].max())
    assert m["h_width_deg"] < 30
    b = run("array", count=6, scan=30, spacing=1.0)
    assert not b.info["checks"]["no_grating_lobes"]
    assert b.values["H"][30] == pytest.approx(b.values["H"][330])
    # Independent, direct sphere summation in z-polar coordinates. No Bessel
    # reduction or autocorrelation, so this catches normalization mistakes.
    u, w = roots_legendre(70)
    phi = np.arange(144) * math.tau / 144
    radial = np.sqrt(1 - u[:, None] ** 2)
    x, y = radial * np.cos(phi), radial * np.sin(phi)
    elem = np.cos(0.5 * math.pi * x) ** 2 / (1 - x * x)
    af = sum(np.exp(1j * j * math.pi * (y - 0.5)) for j in range(6)) / 6
    direct = 2 / np.sum(w * np.mean(elem * abs(af) ** 2, axis=1))
    assert m["directivity_dbi"] == pytest.approx(10 * np.log10(direct), abs=1e-8)
    _, _, d = array_pattern(math.pi, 0.3, 1, 5, "uniform", np.arange(361))
    assert d == pytest.approx(1.640922, rel=1e-6)


def test_patch_modes_and_hemisphere_integral():
    a = run("patch")
    m = a.info["measurements"]
    assert m["tm10_hz"] == pytest.approx(2.51337e9, rel=1e-5)
    assert m["frequency_hz"] == 2.515e9
    assert all(a.info["checks"].values())
    assert a.values["E"][180] < -100
    assert 0 < m["total_efficiency"] < m["radiation_efficiency"] < 1
    fixed = run("patch", observe="fixed", hz=2.45e9)
    assert fixed.info["measurements"]["frequency_hz"] == 2.45e9
    assert run("patch", length=36).info["measurements"]["tm10_hz"] < m["tm10_hz"]
    assert run("patch", er=4).info["measurements"]["tm10_hz"] < m["tm10_hz"]
    assert run("patch", tan_delta=0).info["measurements"]["radiation_efficiency"] == 1
    # Direct integration over just the upper hemisphere. Back radiation = zero.
    u, w = roots_legendre(40)
    r = np.sqrt(1 - ((1 + u[:, None]) / 2) ** 2)
    phi = np.arange(100) * math.tau / 100
    x, y = r * np.cos(phi), r * np.sin(phi)
    freq = m["frequency_hz"]
    integrand = (
        (1 - y * y) * np.sinc(0.04 * freq * y / c) ** 2 * np.cos(math.pi * 0.032 * freq * x / c) ** 2
    )
    direct = 4 / np.dot(w, integrand.mean(axis=1))
    assert m["directivity_dbi"] == pytest.approx(10 * math.log10(direct), abs=1e-8)


def test_two_board_sources_and_unchanged_inputs():
    for suffix in ("AD", "Pro"):
        p = Project.load(EXAMPLES / f"SF-ANT-{suffix}.sform")
        data = p.board.source.read_bytes()
        a = run("patch", p, geometry="board", height=0.1, length=15, feed=3)
        info = a.info["board"]
        assert info["feed_xy_mm"] == pytest.approx([24, 30])
        assert info["fingerprint"] == p.board.fingerprint
        assert a.info["measurements"]["geometry_mm"] == pytest.approx(
            dict(length=32, width=40, feed=-6, height=1.524, board_x=60, board_y=60)
        )
        assert a.info["port"]["s11_re"] == pytest.approx(run("patch").info["port"]["s11_re"], abs=1e-12)
        p.case.settings.gaps_mm = [1.0]
        b = run("patch", p, geometry="board", pad="P0")
        assert b.info["measurements"]["geometry_mm"]["height"] == 1.0
        assert b.info["measurements"]["tm10_hz"] != a.info["measurements"]["tm10_hz"]
        p.board.layers[0] = replace(p.board.layers[0], er=None)
        with pytest.raises(DesignError, match="缺少介质"):
            run("patch", p, geometry="board")
        assert run("patch", p, geometry="board_user", er=4.1).info["measurements"]["er"] == 4.1
        assert p.board.source.read_bytes() == data


def test_unmodelled_copper_is_not_silently_boxed():
    with pytest.raises(DesignError, match="板图"):
        run("patch", geometry="board")
    with pytest.raises(DesignError, match="双层"):
        run("patch", Project.create(), geometry="board")
    b = read_board(EXAMPLES / "SF-ANT.PcbDoc")
    p = Project.create(b)
    with pytest.raises(DesignError, match="不同网络"):
        run("patch", p, geometry="board", pad="P1")
    shape = b.regions[0].geometry
    b.regions[0] = replace(b.regions[0], geometry=shape.difference(box(23, 45, 25, 58)))
    with pytest.raises(DesignError, match="矩形"):
        run("patch", p, geometry="board")
    b.regions[0] = replace(b.regions[0], geometry=shape)
    b.outline = b.outline.difference(box(-1, -1, 1, 2))
    with pytest.raises(DesignError, match="基板"):
        run("patch", p, geometry="board")


def test_invalid_geometry_or_worker(monkeypatch):
    monkeypatch.delenv("SIMULFORM_OPENEMS_PYTHON", raising=False)
    with pytest.raises(DesignError, match="SIMULFORM_OPENEMS_PYTHON"):
        run("patch", solver="openems")
    with pytest.raises(DesignError, match="取消"):
        run("patch", solver="openems", cancel=lambda: True)
    with pytest.raises(DesignError, match="馈点"):
        run("patch", feed=0)
    with pytest.raises(DesignError, match="板"):
        run("patch", width=70)
    with pytest.raises(DesignError, match="扫频"):
        run("patch", observe="fixed", hz=8e9)
    with pytest.raises(DesignError, match="振子"):
        run("dipole", radius=10)
    with pytest.raises(DesignError, match="不完整"):
        check_result({"index": 0, "e": [0]}, dict(angles=180, points=401))


def test_external_result_clock_power_and_frequency_must_agree():
    parameters = dict(angles=4, points=3, start=1e9, stop=3e9, hz=3e9, observe="best", decay=60)
    field = dict(
        steps=5000,
        max_steps=60000,
        timestep_s=1e-12,
        exact_endcriteria=True,
        criterion=1e-6,
        grid=[10, 11, 12],
        points=1320,
        kappa_s_m=0,
        smallest_cell_mm=0.35,
        relative_prad=0.72,
        relative_pacc=0.96,
        relative_pinc=1.0,
        reflected_peak=0.9,
        excitation_hz=[1e9, 3e9],
    )
    result = dict(
        engine="openEMS 0.37.0 / CSXCAD 0.7.0",
        index=1,
        efficiency=0.75,
        peak_directivity=2,
        e=[1, 0.1, 0, 0.1, 1],
        h=[1, 0.2, 0, 0.2, 1],
        s11_re=[0.7, 0, 0.9],
        s11_im=[0, 0.2, 0],
        field=field,
    )
    assert check_result(result, parameters) == result
    for changes in (
        dict(steps=60000),
        dict(points=1321),
        dict(excitation_hz=[1.1e9, 3e9]),
        dict(relative_prad=0.7),
        dict(relative_pinc=1.1),
        dict(criterion=1e-4),
        dict(smallest_cell_mm=math.nan),
    ):
        with pytest.raises(DesignError, match="不完整"):
            check_result({**result, "field": {**field, **changes}}, parameters)
    with pytest.raises(DesignError, match="不完整"):
        check_result(result, {**parameters, "observe": "fixed"})


@pytest.mark.external
@pytest.mark.skipif(not os.getenv("SIMULFORM_TEST_OPENEMS"), reason="opt-in external FDTD")
def test_openems():
    a = run("patch", solver="openems", angles="180", decay=40)
    m = a.info["measurements"]
    assert m["frequency_hz"] == pytest.approx(2.435e9, abs=5e6)
    assert m["directivity_dbi"] == pytest.approx(6.81, abs=0.1)
    assert m["s11_db"] < -20
    assert m["field"]["grid"] == [49, 47, 45]
    assert 0 < m["field"]["steps"] < 30000
    assert m["field"]["excitation_hz"] == [1e9, 3e9]
