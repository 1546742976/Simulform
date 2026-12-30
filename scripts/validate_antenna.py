"""Recompute the antenna reference set with or without the optional FDTD backend."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import platform
import subprocess
import tempfile
from pathlib import Path

import numpy as np

from simulform.project import Project, write_json
from simulform.signals.antenna import _matched_band
from simulform.signals.lab import recipe, run_lab
from simulform.signals.openems import interpreter

ROOT = Path(__file__).resolve().parents[1]
DEMO = ROOT / "examples/antenna"
REFERENCE_HASH = "48745681b3b4b09a9a182a2e257f318714fa1210fec0d0350f88ba63dd3686ac"
# The official script is only run from a separately obtained, verified local copy.
OFFICIAL_RUNNER = """
import sys,runpy
from pathlib import Path
import numpy as np
r=runpy.run_path(sys.argv[1])
np.savez(sys.argv[2],s11=r["s11"],z=r["Zin"],direct=r["E_norm"],theta=r["theta"],f=r["f"])
"""


def run_original(file, dest):
    file = file.resolve()
    if hashlib.sha256(file.read_bytes().replace(b"\r\n", b"\n")).hexdigest() != REFERENCE_HASH:
        raise ValueError("Expected the original openEMS v0.37.0 Simple_Patch_Antenna.py")
    with tempfile.TemporaryDirectory(prefix="simulform-antenna-reference-") as folder:
        env = dict(
            os.environ,
            TMPDIR=folder,
            TEMP=folder,
            TMP=folder,
            MPLCONFIGDIR=folder,
            MPLBACKEND="Agg",
            OPENBLAS_NUM_THREADS="1",
        )
        subprocess.run(
            [interpreter(), "-I", "-X", "utf8", "-c", OFFICIAL_RUNNER, file, dest.resolve()],
            env=env,
            cwd=folder,
            check=True,
            timeout=1800,
        )


def s11(report):
    port = report["port"]
    return np.array(port["s11_re"]) + 1j * np.array(port["s11_im"])


def brief(meta):
    info = meta["info"]
    m = info["measurements"]
    out = {
        k: m[k]
        for k in (
            "frequency_hz",
            "directivity_dbi",
            "gain_dbi",
            "realized_gain_dbi",
            "radiation_efficiency",
            "s11_db",
            "input_r_ohm",
            "input_x_ohm",
            "max_gamma",
            "e_width_deg",
            "h_width_deg",
        )
    }
    out.update(engine=info["engine"], checks=info["checks"])
    freq = np.asarray(info["port"]["frequency_hz"])
    gamma = s11(info)
    out["matched_band"] = _matched_band(
        freq, gamma, int(np.argmin(abs(gamma))), info["parameters"]["match_db"]
    )
    if "geometry_mm" in m:
        ix = int(np.argmin(abs(freq - 2.45e9)))
        z = info["port"]["z0_ohm"] * (1 + gamma[ix]) / (1 - gamma[ix])
        out["at_2450_mhz"] = dict(
            s11_db=float(20 * np.log10(abs(gamma[ix]))), r_ohm=float(z.real), x_ohm=float(z.imag)
        )
    if "field" in m:
        d = m["field"]
        out.update(
            {
                k: d[k]
                for k in (
                    "grid",
                    "steps",
                    "timestep_s",
                    "criterion",
                    "exact_endcriteria",
                    "air_mm",
                    "mesh_mm",
                    "kappa_s_m",
                )
            }
        )
    if "board" in info:
        out["board_fingerprint"] = info["board"]["fingerprint"]
    return out


def run_case(folder, data, project=None):
    capture = run_lab(data, project)
    capture.export(folder)
    write_json(folder / "experiment.json", data)
    return json.loads((folder / "capture.json").read_text("utf-8"))


def field_case(root, kind, board, m, n, boundary, decay, recheck):
    folder = root / f"{kind}-{m}-{n}-{boundary}-{decay}"
    template = "field" if board else "tutorial"
    data = recipe(str(DEMO / f"{template}.json"))
    params = data["config"]["params"]
    params.update(mesh=m, layers=n, boundary=boundary, decay=decay)
    if not recheck:
        run_case(folder, data, board)
    meta = json.loads((folder / "capture.json").read_text("utf-8"))
    actual = meta["info"]
    for k, value in params.items():
        # Convert the gain cut to directivity in compare_original if necessary.
        if k != "metric":
            assert actual["parameters"][k] == value, (folder, k, actual["parameters"][k], value)
    if board:
        assert actual["board"]["fingerprint"] == board.board.fingerprint
    summary = brief(meta)
    assert summary["exact_endcriteria"]
    assert 2.35e9 <= summary["frequency_hz"] <= 2.55e9 and 6 < summary["directivity_dbi"] < 7.5
    if decay >= 60:
        assert summary["checks"]["power"], folder
    print(folder.name, summary["grid"], summary["frequency_hz"], summary["directivity_dbi"], flush=True)
    return summary, actual, folder


def compare_original(root, record):
    summary, info, folder = record
    wave = np.loadtxt(folder / "waveforms.csv", delimiter=",", skiprows=1, encoding="utf-8-sig")
    peak = info["polar"]["peak_dbi"]
    with np.load(root / "official.npz") as data:
        indices = np.rint((data["theta"] % 360) / (wave[1, 0] - wave[0, 0])).astype(int)
        own = wave[indices, 1:] - peak + summary["directivity_dbi"]
        index = int(np.argmin(abs(data["s11"])))
        assert np.allclose(data["f"], info["port"]["frequency_hz"])
        err = np.abs(data["s11"] - s11(info))
        result = dict(
            original_sha256_lf=REFERENCE_HASH,
            min_s11_hz=float(data["f"][index]),
            min_s11_db=float(20 * np.log10(abs(data["s11"][index]))),
            peak_dbi=float(data["direct"].max()),
            max_cut_error_db=float(np.max(abs(own - data["direct"]))),
            max_complex_s11_error=float(np.max(err)),
            rms_complex_s11_error=float(np.sqrt(np.mean(err**2))),
        )
    # The original uses periodic wall-time checks. Compare with a tolerance,
    # never assume the official script exits on the identical timestep.
    assert abs(summary["frequency_hz"] - result["min_s11_hz"]) <= 5e6
    assert abs(summary["directivity_dbi"] - result["peak_dbi"]) < 0.1
    assert result["max_cut_error_db"] < 0.5 and result["rms_complex_s11_error"] < 0.04
    return result


def compare_board(primary: Path, peer: Path):
    """Compare exported PCB simulations at all port and angle samples."""
    left, right = [json.loads((p / "capture.json").read_text("utf-8")) for p in (primary, peer)]
    a, b = left["info"], right["info"]
    assert a["board"]["fingerprint"] == b["board"]["fingerprint"], "Board inputs differ"
    assert a["parameters"] == b["parameters"], "Simulation parameters differ"
    assert a["engine"] == b["engine"], "Solver versions differ"
    assert a["checks"]["power"] and b["checks"]["power"]
    mx, my = a["measurements"], b["measurements"]
    assert mx["geometry_mm"].keys() == my["geometry_mm"].keys()
    for key, value in mx["geometry_mm"].items():
        np.testing.assert_allclose(value, my["geometry_mm"][key], atol=1e-6, rtol=0)
    np.testing.assert_allclose(mx["er"], my["er"], rtol=1e-12)
    np.testing.assert_allclose(mx["field"]["kappa_s_m"], my["field"]["kappa_s_m"], rtol=1e-12)
    assert mx["field"]["grid"] == my["field"]["grid"]
    np.testing.assert_allclose(a["port"]["frequency_hz"], b["port"]["frequency_hz"], rtol=1e-12)
    port_error = abs(s11(a) - s11(b))
    first, second = [
        np.loadtxt(p / "waveforms.csv", delimiter=",", skiprows=1, encoding="utf-8-sig")
        for p in (primary, peer)
    ]
    assert first.shape == second.shape == (int(a["parameters"]["angles"]) + 1, 3)
    np.testing.assert_allclose(first[:, 0], second[:, 0], atol=1e-9)
    cuts_error = abs(first[:, 1:] - second[:, 1:])
    result = dict(
        primary_platform=left["platform"],
        peer_platform=right["platform"],
        board_fingerprint=b["board"]["fingerprint"],
        field=brief(right),
        frequency_shift_hz=my["frequency_hz"] - mx["frequency_hz"],
        directivity_change_db=my["directivity_dbi"] - mx["directivity_dbi"],
        max_cut_error_db=float(cuts_error.max()),
        max_complex_s11_error=float(port_error.max()),
        rms_complex_s11_error=float(np.sqrt(np.mean(port_error**2))),
    )
    assert abs(result["frequency_shift_hz"]) <= 5e6
    assert abs(result["directivity_change_db"]) < 0.1
    assert result["max_cut_error_db"] < 0.5 and result["rms_complex_s11_error"] < 0.04
    return result


def run(args):
    out = args.out.resolve()
    out.mkdir(parents=True, exist_ok=True)
    cases = {
        "epcb2": Project.load(DEMO / "SF-ANT-Pro.sform"),
        "PcbDoc": Project.load(DEMO / "SF-ANT-AD.sform"),
    }
    report = {
        "platform": platform.platform(),
        "mode": "calculated, no antenna hardware measurements",
        "parameters": recipe(str(DEMO / "field.json"))["config"]["params"],
        "analytic": {},
    }
    checks = report["analytic"]
    for key in ("dipole", "array", "patch", "short", "grating"):
        name = str(DEMO / (key + ".json")) if key in {"short", "grating"} else key
        checks[key] = brief(run_case(out / key, recipe(name)))
    assert abs(checks["dipole"]["directivity_dbi"] - 2.151) < 0.002
    assert not checks["grating"]["checks"]["no_grating_lobes"]
    boards = []
    for name, p in cases.items():
        a = run_case(out / ("geometry-" + name), p.analysis["experiments"][0], p)
        boards.append(s11(a["info"]))
        checks[name] = brief(a)
    geometry_error = float(np.max(abs(boards[0] - boards[1])))
    assert geometry_error < 1e-10
    report["analytic_board_max_s11_difference"] = geometry_error
    if args.fdtd or args.recheck:
        ref = field_case(out, "advanced", None, 20, 4, "MUR", 40, args.recheck)
        report["official_setup"] = ref[0]
        if args.tutorial:
            run_original(args.tutorial, out / "official.npz")
        if (out / "official.npz").is_file() and (args.tutorial or args.recheck):
            report["official_reference"] = compare_original(out, ref)
        runs = report["field"] = {}
        pcb = []
        for kind, project in cases.items():
            info, actual, _ = field_case(out, kind, project, 20, 4, "MUR", 60, args.recheck)
            runs[kind] = info
            pcb.append(s11(actual))
        report["field_board_max_s11_difference"] = float(np.max(abs(pcb[0] - pcb[1])))
        assert report["field_board_max_s11_difference"] < 0.005
        if args.peer:
            report["board_comparison"] = compare_board(out / "epcb2-20-4-MUR-60", args.peer)
        for m, n, b in [(24, 4, "MUR"), (32, 4, "MUR"), (32, 6, "MUR"), (24, 4, "PML_8")]:
            runs[f"PcbDoc-{m}-{n}-{b}"] = field_case(
                out, "PcbDoc", cases["PcbDoc"], m, n, b, 60, args.recheck
            )[0]
        report["sensitivity"] = {}
        for a, b in [
            ("PcbDoc", "PcbDoc-24-4-MUR"),
            ("PcbDoc-24-4-MUR", "PcbDoc-32-4-MUR"),
            ("PcbDoc-32-4-MUR", "PcbDoc-32-6-MUR"),
            ("PcbDoc-24-4-MUR", "PcbDoc-24-4-PML_8"),
        ]:
            r0, r1 = runs[a], runs[b]
            delta = dict(
                min_s11_shift_hz=r1["frequency_hz"] - r0["frequency_hz"],
                directivity_change_db=r1["directivity_dbi"] - r0["directivity_dbi"],
                s11_change_db_at_2450_mhz=r1["at_2450_mhz"]["s11_db"] - r0["at_2450_mhz"]["s11_db"],
            )
            report["sensitivity"][f"{a} to {b}"] = delta
    write_json(out / "reference-antenna.json", report)
    print(out / "reference-antenna.json")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--out", type=Path, default=ROOT / ".work/em/checks")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--fdtd", action="store_true", help="also run the external field solver")
    mode.add_argument("--recheck", action="store_true", help="check previously produced FDTD outputs")
    parser.add_argument("--tutorial", type=Path, help="official v0.37.0 Simple_Patch_Antenna.py")
    parser.add_argument("--peer", type=Path, help="compare another SF-ANT-Pro field.json report folder")
    options = parser.parse_args()
    if options.tutorial and not options.fdtd:
        parser.error("--tutorial requires --fdtd")
    if options.peer and not (options.fdtd or options.recheck):
        parser.error("--peer requires --fdtd or --recheck")
    run(options)
