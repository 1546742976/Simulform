"""Verify a live coupled run and then compare its analog waveform with ngspice."""

from __future__ import annotations

import argparse
import platform
from pathlib import Path

import numpy as np

from simulform.firmware.images import TARGETS
from simulform.project import write_json
from simulform.signals.circuit import Analysis, Experiment, Stimulus, simulate
from simulform.signals.lab import recipe, run_lab


def analog_check(capture):
    p = capture.info["parameters"]
    x = capture.x
    y = capture.values["V(OUT)"]
    points = np.flatnonzero(np.diff(y)) + 1
    stim = [[0.0, float(y[0])]]
    for n in points:
        when = float(x[n])
        if when - 1e-10 <= stim[-1][0]:
            raise ValueError("output pulses too close for the independent verification")
        stim.extend([[when - 1e-10, float(y[n - 1])], [when, float(y[n])]])
    stim.append([float(x[-1]), float(y[-1])])
    e = Experiment(
        "RC 验证",
        f"V1 IN 0 @source\nR1 IN OUT {p['r'] + p['driver']:.12g}\nC1 OUT 0 {p['c']:.12g}",
        ["V(OUT)"],
        Analysis("tran", duration=p["duration"], step=1e-7),
        Stimulus("pwl", samples=stim),
    )
    spice = simulate(e)
    error = np.interp(x, spice.x, spice.values["V(OUT)"]) - capture.values["V(C)"]
    return float(np.max(np.abs(error)))


def check(target, backend, dest):
    summary = []
    fingerprints = set()
    for cap, ns, on in [
        (100, 500, True),
        (200, 500, True),
        (100, 250, True),
        (200, 250, True),
        (100, 500, False),
    ]:
        d = recipe(target)
        opts = d["config"]["params"]
        opts.update(backend=backend, c=cap * 1e-9, dt=ns * 1e-9, feedback="connected" if on else "open")
        c = run_lab(d)
        info = c.info
        m = info["measurements"]
        checks = info["checks"]
        fingerprints.add(info["firmware"]["sha256"])
        assert checks["started"] and checks["sampling"] and not m["missed"]
        assert abs(m["charge_s"] - cap * 1e-6 * np.log(2)) < 1e-10
        assert checks["feedback"] == on
        if on:
            assert 0 <= m["input_delay_s"] <= ns * 1e-9 + 1e-12
            assert m["response_s"] is not None and m["response_s"] >= 0 and m["cycles"] >= 1
        else:
            assert not m["cycles"] and m["input_s"] is None and m["stop_s"] is None
        err = analog_check(c)
        assert err < 1e-4, err
        slug = f"{target}-{backend}-{cap}-{ns}-" + ("loop" if on else "open")
        out = dest / slug
        c.export(out)
        write_json(out / "experiment.json", d)
        summary.append(
            dict(id=slug, **m, checks=checks, spice_peak_error_v=err, sha256=info["firmware"]["sha256"])
        )
        print(slug, round(m["charge_s"] * 1e6, 5), m["cycles"], round(err * 1e6, 4), flush=True)
    assert len(fingerprints) == 1
    assert summary[1]["pulse_s"] > 1.9 * summary[0]["pulse_s"]
    for i in range(2):
        assert abs(summary[i]["pulse_s"] - summary[i + 2]["pulse_s"]) < 1e-6
    return summary


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--backend", choices=["local", "renode", "picsimlab"], default="local")
    parser.add_argument("--out", type=Path, default=Path("output/firmware"))
    parser.add_argument("--target", choices=list(TARGETS))
    args = parser.parse_args()
    data = {"system": platform.platform(), "results": []}
    for device in [args.target] if args.target else TARGETS:
        if args.backend != "local" and (device in ("esp32", "esp32c3")) != (args.backend == "picsimlab"):
            if args.target:
                parser.error("backend and target mismatch")
            continue
        data["results"].extend(check(device, args.backend, args.out))
    write_json(args.out / (args.backend + ("-" + args.target if args.target else "") + ".json"), data)
