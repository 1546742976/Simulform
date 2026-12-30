"""Check the extracted program using the standard library only, with an isolated search path."""

from __future__ import annotations

import argparse
import json
import os
import platform
import subprocess
from pathlib import Path

LABS = [
    "adc",
    "can",
    "dc",
    "diode",
    "discharge",
    "divider",
    "i2c",
    "lowpass",
    "mos",
    "opamp",
    "pulse",
    "pwl",
    "pwm",
    "rlc",
    "rs485",
    "sine",
    "spi",
    "square",
    "step",
    "threephase",
    "triangle",
    "uart",
]


def i2c_controls(project, demos, work, run, data):
    """Verify an asymmetric trace, receiver undershoot and an incomplete clock."""
    checks = {}
    for line, params in (
        ("SCL", dict(pullup=1100)),
        ("SDA", dict(pullup=220, ron=20, cap=15e-12, vol=0.25, iol=0.03)),
        ("missing", dict(pullup=2200, ron=1200)),
    ):
        experiment = json.loads((project / "experiment-02/experiment.json").read_text("utf8"))
        routes = experiment.pop("routes")
        if line in routes:
            experiment["routes"] = {line: routes[line]}
        experiment["config"]["params"].update(params)
        experiment["config"]["name"] = f"I²C · {line}"
        source = work / f"control-{line}.json"
        dest = work / f"control-{line}"
        source.write_text(json.dumps(experiment, ensure_ascii=False), encoding="utf8")
        run("--signal", source, "--design", demos / "SF-01-signals.sform", "-o", dest)
        info = data(dest)["info"]
        flags = info["checks"]
        values = info["measurements"]
        assert not flags["sink"] and not flags["electrical"]
        if line == "missing":
            assert not any(flags.values()) and values["decoded"] == [None, None]
        else:
            assert flags["data"] and flags["timing"]
            if line == "SCL":
                assert values["SCL"]["sink_a"] > 0.003 > values["SDA"]["sink_a"]
                assert values["SCL"]["low_pullup_a"] < 0.003
            else:
                assert abs(values["SDA"]["vol_v"] - 0.275) < 1e-4
        checks[line] = {"checks": flags, "SCL": values["SCL"], "SDA": values["SDA"]}
    return checks


def advanced(lab, labs, demos, work, run, data):
    """Run the packaged plots and repeat positive and negative controls."""

    def files(path, *names):
        html = (path / "signals.html").read_text("utf8")
        for name in names:
            assert (path / name).stat().st_size > 16 and name in html, (path, name)

    for key in ("pcie", "hdmi", "ddr", "ethernet", "usb", "eye"):
        c = lab[key]["info"]
        assert c["checks"]["eye"] and c["measurements"]["sample_errors"] == 0
        files(labs / key, "eye.svg", "response.svg", "eye.csv", "channel.csv")
    a = lab["pcie"]["info"]["measurements"]
    assert abs(a["eye_height_v"] - 0.68982) < 1e-4
    assert abs(a["eye_width_ui"] - 0.947718) < 1e-4
    assert abs(lab["tdr"]["info"]["measurements"]["round_trip_s"] * 1e9 - 2.001385) < 1e-4
    assert lab["xtalk"]["info"]["checks"]["fext"] is False
    assert lab["skew"]["info"]["checks"]["skew"]
    for key in ("touchstone", "rfline", "rfmatch"):
        assert lab[key]["info"]["checks"]["passive"]
        files(labs / key, "smith.svg", "rf.csv")
    for key in ("dipole", "array", "patch"):
        assert lab[key]["info"]["checks"]["power"]
        files(labs / key, "polar.svg", "port.svg", "impedance.svg", "port.csv", "network.s1p")
    assert abs(lab["dipole"]["info"]["measurements"]["directivity_dbi"] - 2.15088) < 0.0001
    for key in ("pcie", "rf/lowpass.s2p", "patch"):
        image = work / (Path(key).stem + ".png")
        run("--lab", demos / key if "/" in key else key, "--smoke", image)
        assert image.stat().st_size > 10000 and image.read_bytes().startswith(b"\x89PNG")
    print("eye, Smith and polar views passed", flush=True)

    high = work / "高速板"
    run("--signal", "project", "--design", demos / "highspeed/SF-01-highspeed.sform", "-o", high)
    hs = [data(high / f"experiment-{i:02d}")["info"] for i in range(1, 15)]
    assert not hs[4]["checks"]["fext"] and hs[5]["checks"]["fext"]
    assert not hs[6]["checks"]["skew"] and hs[7]["checks"]["eye"]
    assert hs[9]["measurements"]["sample_errors"] > 0
    assert set(hs[11]["routes"]) == {"P", "N"} and set(hs[13]["routes"]) == {"LINE"}
    net = work / "混模"
    run("--signal", demos / "rf/mixed.ts", "-o", net)
    mixed = data(net)["info"]
    assert mixed["rf"]["transfer"] == "SDD21"
    assert abs(mixed["measurements"]["group_delay_s"] * 1e12 - 255) < 0.01
    readback = work / "回读"
    run(
        "--signal",
        net / "network.s4p",
        "-o",
        readback,
    )
    assert data(readback)["info"]["rf"]["transfer"] == "SDD21"

    cases = {}
    for tag, name in (("Pro", "epcb2"), ("AD", "PcbDoc")):
        folder = work / ("贴片 " + tag)
        folder.mkdir(exist_ok=True)
        assert (demos / ("antenna/SF-ANT." + name)).is_file()
        run("--signal", "project", "--design", demos / f"antenna/SF-ANT-{tag}.sform", "-o", folder)
        c = data(folder / "experiment-01")["info"]
        n = data(folder / "experiment-02")["info"]
        assert c["checks"]["matching"] and not n["checks"]["matching"]
        cases[tag] = c["measurements"]["tm10_hz"]
    assert abs(cases["Pro"] - cases["AD"]) < 1.0
    print("board and channel sweeps", cases, flush=True)
    return dict(
        pcie_height_v=a["eye_height_v"],
        pcie_width_ui=a["eye_width_ui"],
        mixed_delay_s=mixed["measurements"]["group_delay_s"],
        tm10_hz=cases,
    )


def verify(app, dest):
    app = app.resolve()
    demos = app.parent / "examples"
    work = (dest / "信号 实验").resolve()
    work.mkdir(parents=True, exist_ok=True)
    env = {
        k: v
        for k, v in os.environ.items()
        if not k.upper().startswith(
            ("QT_", "PYTHON", "VIRTUAL_ENV", "CONDA", "SIMULFORM_", "SPICE_", "LD_LIBRARY_PATH")
        )
    }
    if os.name == "nt":
        env["PATH"] = os.environ["SystemRoot"] + r"\System32;" + os.environ["SystemRoot"]
    else:
        env["PATH"] = "/usr/bin:/bin"
    env.update(
        OPENBLAS_NUM_THREADS="1",
        QT_QPA_PLATFORM="xcb" if env.get("DISPLAY") and os.name != "nt" else "offscreen",
    )

    def run(*args):
        proc = subprocess.run(
            [app, *args], env=env, cwd=work, check=False, timeout=1800, capture_output=True, encoding="utf8"
        )
        if proc.returncode:
            raise RuntimeError(str(proc.returncode) + "\n" + proc.stdout + proc.stderr)
        return proc.stdout

    def data(path):
        for name in ("waveforms.csv", "metrics.csv", "signals.html", "experiment.json", "capture.json"):
            assert (path / name).stat().st_size > 12, (path, name)
        return json.loads((path / "capture.json").read_text("utf8"))

    version = run("--version").strip().removeprefix("Simulform ")
    screenshot = work / "I2C.png"
    run("--lab", "i2c", "--smoke", screenshot)
    raw = screenshot.read_bytes()
    assert raw.startswith(b"\x89PNG") and len(raw) > 10000
    print(env["QT_QPA_PLATFORM"], len(raw), flush=True)
    labs = work / "all"
    listing = run("--signal", "list").splitlines()
    keys = [l.split()[0] for l in listing if l.strip()]
    assert set(LABS).issubset(keys), keys
    run("--signal", "all", "-o", labs)
    report = {
        "version": version,
        "os": platform.platform(),
        "display": env["QT_QPA_PLATFORM"],
        "samples": {},
    }
    lab = {}
    for key in keys:
        meta = data(labs / key)
        assert meta["version"] == version, (version, key, meta["version"])
        lab[key] = meta
        report["samples"][key] = meta["samples"]
        if key in LABS:
            assert meta["info"]["engine"] == "ngspice-47", key
            assert (labs / key / "solver.cir").is_file()
    report["checks"] = {name: meta["info"].get("checks", {}) for name, meta in lab.items()}
    report["motor"] = {
        key: {
            name: lab[key]["info"]["measurements"][name]
            for name in ("peak_bus_a", "ripple_a", "coil_rms_a", "coil_loss_w")
        }
        for key in ("pwm", "threephase")
    }
    assert abs(lab["divider"]["metrics"]["V(OUT)"]["value"] - 2.5) < 1e-6
    assert abs(lab["lowpass"]["metrics"]["V(OUT)"]["minus_3db_hz"] - 159.155) < 0.05
    assert lab["i2c"]["info"]["checks"]["data"] and not lab["i2c"]["info"]["checks"]["electrical"]
    for k in ("uart", "spi", "can", "rs485"):
        assert lab[k]["info"]["measurements"]["decoded"] == [165, 60], k
        assert all(lab[k]["info"]["checks"].values()), k
        assert (labs / k / "events.csv").is_file()
    assert abs(lab["pwm"]["info"]["measurements"]["ripple_a"] - 0.73614) < 0.001
    assert lab["adc"]["info"]["measurements"]["bad_samples"] == 0
    for k in ("stm32f407", "esp32c3", "esp32", "fe310"):
        info = lab[k]["info"]
        assert all(info["checks"].values())
        assert abs(info["measurements"]["charge_s"] * 1e6 - 69.314718) < 1e-4
        assert info["measurements"]["interrupts"] >= 3
    assert all(lab["pair"]["info"]["checks"].values())
    print(len(keys), "experiments passed", flush=True)
    run("--signal", demos / "signals/divider.cir", "-o", work / "cir")
    assert abs(data(work / "cir")["metrics"]["V(out)"]["value"] - 2.5) < 1e-6
    project = work / "工程"
    run("--signal", "project", "--design", demos / "SF-01-signals.sform", "-o", project)
    a, b, c = [data(project / f"experiment-{i:02d}")["info"] for i in range(1, 4)]
    assert set(a["routes"]) == {"SDA", "SCL"}
    assert not a["checks"]["electrical"] and all(b["checks"].values())
    assert abs(a["measurements"]["rise_s"] * 1e9 - 402.73) < 0.5
    assert abs(b["measurements"]["rise_s"] * 1e9 - 188.51) < 0.5
    assert abs(c["comparison"]["lag_s"] - 10e-6) < 1e-7 and c["comparison"]["rms"] < 3e-5
    assert (project / "experiment-03/comparison.csv").is_file()
    report.update(rise_ns=[q["measurements"]["rise_s"] * 1e9 for q in (a, b)], rms_v=c["comparison"]["rms"])
    print(report["rise_ns"], report["rms_v"], flush=True)
    pair = work / "固件"
    run("--signal", "project", "--design", demos / "SF-01-firmware.sform", "-o", pair)
    fw = [data(pair / f"experiment-{i:02d}")["info"] for i in range(1, 6)]
    assert len({i["firmware"]["sha256"] for i in fw[:3]}) == 1
    first, second, dead = [i["measurements"] for i in fw[:3]]
    assert second["pulse_s"] > 1.9 * first["pulse_s"] and dead["cycles"] == 0
    assert all(fw[3]["checks"].values()) and not fw[4]["checks"]["ab"]
    report.update(charge_us=[i["charge_s"] * 1e6 for i in (first, second)], paired=fw[3]["checks"])
    diagnostics = json.loads(run("--check-engines", "core"))
    assert set(diagnostics) == {"board", "signals", "local", "spice"} and all(
        v["passed"] for v in diagnostics.values()
    )
    report["self_tests"] = {k: v["result"] for k, v in diagnostics.items()}
    import tempfile

    with tempfile.TemporaryDirectory(dir=work, prefix="两线检查-") as tmp:
        report["i2c_controls"] = i2c_controls(project, demos, Path(tmp), run, data)
    with tempfile.TemporaryDirectory(dir=work, prefix="三组上拉-") as tmp:
        sweep = Path(tmp) / "results"
        run("--signal", "i2c", "--sweep", "pullup=1k,2.2k,4.7k", "-o", sweep)
        entries = [data(sweep / f"case-{i:02d}")["info"] for i in range(1, 4)]
        assert all(c["checks"]["data"] for c in entries)
        assert (
            not entries[0]["checks"]["sink"]
            and all(entries[1]["checks"].values())
            and not entries[2]["checks"]["rise"]
        )
        assert all((sweep / p).stat().st_size > 80 for p in ("sweep.csv", "sweep.html", "sweep.json"))
        report["pullup_ns"] = [c["measurements"]["rise_s"] * 1e9 for c in entries]
    report["advanced"] = advanced(lab, labs, demos, work, run, data)
    (dest / "signals-verified.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=2), encoding="utf8"
    )


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("executable", type=Path)
    p.add_argument("dest", type=Path)
    args = p.parse_args()
    verify(args.executable, args.dest)
