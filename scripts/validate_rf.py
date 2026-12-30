"""Regenerate original RF examples and independently check the RF solver.

Run as python -m scripts.validate_rf from the source tree. See docs/rf.md.
"""

from __future__ import annotations

import argparse
import hashlib
import sys
from pathlib import Path
from urllib.request import urlopen

import numpy as np

from simulform.project import write_json
from simulform.signals.field import C0
from simulform.signals.rf import MODELS
from simulform.signals.rf_circuits import butterworth
from simulform.signals.rf_line import manual_strip, propagation
from simulform.signals.rf_view import network_capture
from simulform.signals.touchstone import Network, attach_network, read_network, write_network

STEP = dict(
    kind="field",
    start=100e6,
    stop=14e9,
    count=279,
    width_mm=0.880,
    length_mm=20,
    h_mm=1.55,
    copper_um=35,
    er=4.849,
    tand=0.0213,
    launch_mm=2.941,
    reference="trl",
    steps="auto",
)


def examples(folder):
    """Only synthetic waveforms and solver settings are distributed."""
    folder.mkdir(parents=True, exist_ok=True)
    freq = np.linspace(10e6, 5e9, 500)
    write_network(folder / "lowpass.s2p", butterworth(freq, 1e9, 50))
    f = np.linspace(100e6, 3e9, 291)
    load = Network(f, np.full((len(f), 1, 1), -1 / 3), 50, labels=("25 ohm",))
    write_network(folder / "load.s1p", load)
    f = freq[1::2]
    waves = np.zeros((len(f), 4, 4), complex)
    for port, delay in enumerate([250e-12, 260e-12]):
        waves[:, port, port + 2] = waves[:, port + 2, port] = 0.95 * np.exp(-2j * np.pi * f * delay)
    # Add a small reflection at each end and weak same-end coupling.
    for port in (0, 2):
        waves[:, port, port] = waves[:, port + 1, port + 1] = 0.01 * np.exp(-2j * np.pi * f * 20e-12)
        waves[:, port, port + 1] = waves[:, port + 1, port] = 0.02 * np.exp(-2j * np.pi * f * 40e-12)
    pair = Network(f, waves, 50, labels=("IN+", "IN-", "OUT+", "OUT-"))
    write_network(folder / "pair.s4p", pair)
    write_network(folder / "mixed.ts", pair.mixed([(0, 1), (2, 3)]))
    config = MODELS["rfline"].config(STEP)
    config["name"] = "FR-4 · 两个台阶 · 宽线 TRL 参考"
    write_json(folder / "fr4-step.json", {"type": "rfline", "config": config})


# Only the source URLs, file digests and reduced numerical results are stored here.
SOURCES = {
    "gerber2ems": ("antmicro/gerber2ems", "487f5478ff29cb54a08aacdbd948753000ba0773"),
    "FYSA": ("anarthrous-eda/FYSA", "d1651cdd9b73a904280d78df822d18f9eeb9bd7b"),
}
REF = "FYSA/ExampleDesigns/Validation_FR4_Microstrip/reference/"
INPUTS = {
    "gerber2ems/examples/filter/vna/s11.s1p": "0e1935d2be01640832f77452c4e3c1c0212fef301489b54ee966135f5a044d9d",
    "gerber2ems/examples/filter/vna/s21.s1p": "5afabbf64fb8d214d340cb2e07c6c2449aeb70322ec538b2bb2363d14e4d25b1",
    "FYSA/tests/data/crosscheck/via_shapes/pair_via_through.s4p": "0b29b2722216dea3a6f007461409759bd2882c379b61786d0720a4fb9f8dfa4d",
    "FYSA/tests/data/crosscheck/openems/line_fine.s2p": "9f8365e2ee7e485a3094be933b7c8d42a98ca98e0054199049b1102349e10b11",
    REF + "line_90ohm_step.s2p": "4eed53db7863527e950bb9c7e2c4dea30f0374deccbc49f98b7f4bb86c6bb9c4",
    REF + "fysa_line_90ohm_step.s2p": "1a2ace2df0fe8d1b18aa9c4a22705df39f73925e8380afc985f5907d5b561077",
    REF + "line_50ohm_eeff_loss.csv": "1fc3d755fe5f843fa17bf929d8a11df190cb39e48c396c1c9830cd6d5d0cb6c4",
}


def inputs(folder, fetch):
    for path, digest in INPUTS.items():
        project, rel = path.split("/", 1)
        repo, commit = SOURCES[project]
        url = f"https://raw.githubusercontent.com/{repo}/{commit}/{rel}"
        file = folder / path
        missing = not file.is_file()
        if missing:
            if not fetch:
                raise FileNotFoundError(f"Missing {file}. Supply --upstream DIR or allow --fetch.")
            with urlopen(url, timeout=30) as response:
                raw = response.read(1_000_000)
        else:
            raw = file.read_bytes()
        if hashlib.sha256(raw).hexdigest() != digest:
            raise ValueError(
                f"Unexpected input or line endings for {path}. Use a clean directory with --fetch."
            )
        if missing:
            file.parent.mkdir(parents=True, exist_ok=True)
            file.write_bytes(raw)
        yield file, dict(source=url, sha256=digest)


def check(value, limit, what):
    if not np.isfinite(value) or value > limit:
        raise ValueError(f"{what} = {value} exceeds {limit}")
    return float(value)


def rms(delta):
    return float(np.sqrt(np.mean(np.abs(delta) ** 2)))


def circuit_checks(rf):
    f = np.linspace(10e6, 5e9, 500)
    a = rf.media.DefinedGammaZ0(frequency=rf.Frequency.from_f(f, unit="Hz"), z0=50)
    inductance = 50 / (2 * np.pi * 1e9)
    capacitance = 2 / (50 * 2 * np.pi * 1e9)
    reference = a.inductor(inductance) ** a.shunt_capacitor(capacitance) ** a.inductor(inductance)
    got = butterworth(f, 1e9, 50)
    return dict(
        lowpass_skrf_max_abs=check(np.max(abs(reference.s - got.s)), 1e-12, "lowpass S"),
        lowpass_analytic_power_max_abs=check(
            np.max(abs(abs(got.s[:, 1, 0]) ** 2 - 1 / (1 + (f / 1e9) ** 6))), 1e-12, "power"
        ),
        cutoff_loss_db=float(-20 * np.log10(abs(got.s[99, 1, 0]))),
        points=len(f),
        cutoff_hz=1e9,
        reference_ohm=50,
    )


def example_checks(rf):
    """scikit-rf stores each pair as D, C on adjacent physical indices."""
    folder = Path(__file__).resolve().parents[1] / "examples" / "rf"
    result = {}
    for name in ("load.s1p", "lowpass.s2p", "pair.s4p", "mixed.ts"):
        file = folder / name
        actual = read_network(attach_network(file))
        other = rf.Network(str(file))
        order = [0, 2, 1, 3] if name == "mixed.ts" else list(range(actual.nports))
        np.testing.assert_array_equal(other.f, actual.frequency)
        np.testing.assert_array_equal(other.z0[:, order], np.broadcast_to(actual.z0, other.z0.shape))
        result[name] = dict(
            skrf_indices=order,
            max_s_difference=check(np.max(abs(actual.s - other.s[:, order, :][:, :, order])), 1e-12, name),
        )
    return result


def parse_checks(rf, folder, fetch):
    files = {}
    measured = {}
    for file, summary in inputs(folder, fetch):
        files[file.name] = summary
        if file.suffix == ".csv":
            continue
        network = read_network(attach_network(file))
        other = rf.Network(str(file))
        measured[file.name] = network
        summary.update(
            frequencies=len(network.frequency),
            ports=network.nports,
            range_hz=network.frequency[[0, -1]].tolist(),
            reference_ohm=None if network.placeholder else network.z0.tolist(),
            max_frequency_error_hz=check(np.max(abs(network.frequency - other.f)), 1e-4, "frequency"),
            max_s_difference=check(np.max(abs(network.s - other.s)), 1e-12, "S matrix"),
        )
        if network.nports == 4:
            other.renormalize(50)
            actual = network.renormalized(50)
            summary["max_s_difference_after_renormalization_to_50_ohm"] = check(
                np.max(abs(actual.s - other.s)), 1e-12, "renormalized S"
            )
            other.se2gmm(p=2)
            converted = actual.mixed([(0, 1), (2, 3)])
            summary["max_s_difference_after_se_to_mixed"] = check(
                np.max(abs(converted.s - other.s)), 1e-12, "mixed S"
            )
            summary["max_s_difference_after_mixed_roundtrip"] = check(
                np.max(abs(converted.single_ended().s - actual.s)), 1e-12, "restored S"
            )
    return files, measured


def filter_checks(networks):
    refl, transfer = (networks[k] for k in ("s11.s1p", "s21.s1p"))
    np.testing.assert_array_equal(refl.frequency, transfer.frequency)
    f = transfer.frequency
    s = np.abs(transfer.s[:, 0, 0])
    i = int(np.argmax(s))
    c = network_capture(refl, engine="VNA", monitor=f[i])
    t = network_capture(transfer, engine="VNA", monitor=f[i], forward=True)
    m = c.info["measurements"]
    peak = t.info["measurements"]
    ok = s >= s[i] / np.sqrt(2)
    lo = int(np.flatnonzero(~ok[:i])[-1]) + 1 if not ok[:i].all() else 0
    hi = int(np.flatnonzero(~ok[i:])[0]) + i - 1 if not ok[i:].all() else len(s) - 1
    return dict(
        source="antmicro/gerber2ems, VNA filter. S11 and S21 only, no reverse data.",
        peak_s21_hz=float(f[i]),
        peak_insertion_loss_db=peak["insertion_loss_db"],
        peak_group_delay_s=peak["group_delay_s"],
        peak_return_loss_db=m["return_loss_db"],
        half_power_sampled_interval_hz=f[[lo, hi]].tolist(),
        max_abs_s11=m["max_singular_value"],
        max_abs_s11_hz=m["peak_sigma_hz"],
        abs_s11_above_1p000001=m["nonpassive_points"],
    )


def solve(params):
    model = MODELS["rfline"]
    return model.run(model.values(params), None, None)


def line_bands(f, got, expected, limits):
    if isinstance(got, Network):
        freq, values = got.frequency, got.s[:, :, 0]
    else:
        freq, values = got.x, np.column_stack((got.values["S11"], got.values["S21"]))
    np.testing.assert_allclose(freq, f, rtol=1e-12)
    result = {}
    for ghz in limits:
        mask = f <= ghz * 1e9
        delta = values[mask] - expected[mask]
        result[f"to_{ghz}_GHz"] = {"S11": rms(delta[:, 0]), "S21": rms(delta[:, 1])}
    return result


def stepped_checks(networks):
    measurement = networks["line_90ohm_step.s2p"]
    benchmark = networks["fysa_line_90ohm_step.s2p"]
    if not (measurement.placeholder and benchmark.placeholder):
        raise ValueError("TRL reference must not be interpreted as R 50")
    f = measurement.frequency
    data = (measurement.s[:, :, 0] + measurement.s[:, ::-1, 1]) * 0.5
    bands = (5, 10, 14)
    rows = {"FYSA": line_bands(f, benchmark, data, bands)}
    for method in ("microstrip", "field"):
        for steps in ("off", "auto"):
            got = solve(dict(STEP, kind=method, steps=steps))
            rows[f"{method}_steps_{steps}"] = line_bands(f, got, data, bands)
    final = rows["field_steps_auto"]["to_14_GHz"]
    check(final["S11"], 0.05, "20 mm stepped S11")
    check(final["S21"], 0.03, "20 mm stepped S21")
    return dict(
        source="https://github.com/ZiadHatab/SMA-PCB-mTRL-kit/tree/031c6947e991b8d8807231ca0fbf627c27d32279",
        instrument="R&S ZVA67, 2023-06-01. Derived TRL data from the pinned FYSA files.",
        planes="Both ends of the 20 mm narrow trace. Traveling waves referenced to each model's own wide line.",
        parameters=MODELS["rfline"].values(STEP),
        calibration="Dk and Df previously fitted on a different 2.941 mm line. No fitting to the 0.880 mm trace.",
        metric="sqrt(mean(abs(model - measured)**2)), measured = [(S11+S22)/2, (S21+S12)/2]",
        rms_complex=rows,
    )


def wide_checks(file):
    ghz, ee, _, loss, _ = np.loadtxt(file, delimiter=",", skiprows=1).T
    f = ghz * 1e9
    cfg = MODELS["rfline"].values(STEP)
    wide = manual_strip(cfg, width=cfg["launch_mm"])
    _, gamma = propagation(wide, f, cfg, set())
    predicted = (gamma.imag * C0 / (2 * np.pi * f)) ** 2
    attenuation = 20 / np.log(10) * gamma.real * 0.01
    return dict(
        note="Calibration line only, not independent validation.",
        effective_permittivity_rms=rms(predicted - ee),
        effective_permittivity_max_relative_error=check(np.max(abs(predicted / ee - 1)), 0.02, "wide Dk"),
        attenuation_db_per_cm_rms=rms(attenuation - loss),
    )


def openems_checks(networks):
    source = networks["line_fine.s2p"]
    if not source.placeholder:
        raise ValueError("The 1-ohm reference is a placeholder")
    params = dict(
        start=1e8,
        stop=3e10,
        count=300,
        width_mm=0.4,
        length_mm=12,
        h_mm=0.2,
        copper_um=0.01,
        er=4.2,
        tand=0,
        launch_mm=0.4,
        reference="trl",
        loss="none",
        kind="field",
    )
    result = solve(params)
    rows = line_bands(source.frequency, result, source.s[:, :, 0], (10, 20, 30))
    check(rows["to_30_GHz"]["S21"], 0.03, "12 mm line S21")
    return dict(
        note="FYSA openEMS FDTD lossless line, endpoints at +/-6 mm. The source uses zero thickness. Simulform uses 0.01 um.",
        parameters=params,
        rms_complex=rows,
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--examples", type=Path, help="Only generate synthetic fixtures at DIR.")
    parser.add_argument("--upstream", type=Path, default=Path(".work/upstream"))
    parser.add_argument(
        "--fetch", action="store_true", help="Download missing hash-pinned reference files."
    )
    parser.add_argument("--site", type=Path, help="Directory containing a detached scikit-rf installation.")
    parser.add_argument("--out", type=Path, default=Path("output/rf/validation.json"))
    args = parser.parse_args()
    if args.examples:
        examples(args.examples)
        return
    if args.site:
        sys.path.append(str(args.site.resolve()))
    import skrf as rf

    files, networks = parse_checks(rf, args.upstream, args.fetch)
    results = dict(
        scikit_rf=rf.__version__,
        numpy=np.__version__,
        inputs=files,
        examples=example_checks(rf),
        circuit=circuit_checks(rf),
        filter_vna=filter_checks(networks),
        fr4_step=stepped_checks(networks),
        fr4_wide=wide_checks(args.upstream / REF / "line_50ohm_eeff_loss.csv"),
        openems_line=openems_checks(networks),
    )
    args.out.parent.mkdir(parents=True, exist_ok=True)
    write_json(args.out, results)
    print("Validation passed", args.out)


if __name__ == "__main__":
    main()
