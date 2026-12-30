"""Exercise a packaged app as a user, including repeated sessions with a fresh environment."""

from __future__ import annotations

import argparse
import csv
import json
import math
import os
import platform
import subprocess
from pathlib import Path

from .reference_boards import DIR, ROOT, check

EXTRA = {
    "立创旧版": (
        "easyeda-legacy",
        DIR / "ProDoc_PCB1_2024-05-20.epro",
        [],
        "EasyEDA Pro 1",
        2562,
        1124,
        1.1540790698,
        "b303ca06b2f094181e65f4265b11a9349b15426353ec01eebdd57d4d6fc8d6cc",
    ),
    "立创 Pro 3": (
        "easyeda-pro3",
        ROOT / ".work/upstream/easyeda-viewer/samples/RA6E2-eprj3",
        ["--key", "PCB1"],
        "EasyEDA Pro 3",
        175,
        113,
        0.4739280953,
        "01784c0aae9252282e88236a59a8a304e19b7af0138e4ae90d7647dd4eeddda6",
    ),
    "立创标准": (
        "easyeda-std",
        DIR / "pcb.json",
        [],
        "EasyEDA Std",
        207,
        75,
        1.3672770524,
        "5c93f363f232ba8e684cdcfa98de5378588e15964d398003e3d9ddf4e3dace9a",
    ),
    "AD 二进制": (
        "altium-6",
        DIR / "PCB_Business_Card.PrjPcb",
        [],
        "Altium PCB 6",
        20,
        1,
        15.4976981958,
        "4b63c479c2d69f588ef7dfb9aa2bb6e7484d0525b25674258581953fd39b0aaa",
    ),
}


def verify(app, dest, repeat=2, formats=False):
    app = app.resolve()
    check()
    work = dest.resolve() / "离线 复核"
    work.mkdir(parents=True, exist_ok=True)
    log = {"platform": platform.platform(), "archive": app.parent.name, "cases": {}}
    env = {
        k: v
        for k, v in os.environ.items()
        if not k.upper().startswith(
            ("PYTHON", "VIRTUAL_ENV", "CONDA", "QT_", "SIMULFORM_", "SPICE_", "LD_LIBRARY_PATH")
        )
    }
    if os.name == "nt":
        env["PATH"] = os.environ["SystemRoot"] + r"\System32;" + os.environ["SystemRoot"]
    else:
        env["PATH"] = "/usr/bin:/bin"
    env["OPENBLAS_NUM_THREADS"] = "1"

    def cmd(*args):
        proc = subprocess.run(
            [app, *args], cwd=work, env=env, capture_output=True, encoding="utf8", timeout=2400, check=False
        )
        if proc.returncode:
            raise RuntimeError(proc.stderr + proc.stdout)
        return proc.stdout

    log["version"] = cmd("--version").strip().removeprefix("Simulform ")
    tasks = [
        ("内置", "demo", []),
        ("基准", "reference", []),
        ("立创", DIR / "Loop0.epro2", ["--key", "4 Charger pack"]),
        ("AD", DIR / "Loop0_Charger_Board.PcbDoc", []),
    ]
    if formats:
        tasks.extend((label, case[1], case[2]) for label, case in EXTRA.items())
    for label, filename, options in tasks:
        path = work / (label + ".sform")
        if label in EXTRA:
            name, _, _, kind, pads, vias, expected_drop, digest = EXTRA[label]
            summary = json.loads(cmd("--inspect", filename, *options))
            assert (summary["format"], summary["pads"], summary["vias"]) == (kind, pads, vias), summary
            assert summary["fingerprint"] == digest, (label, summary["fingerprint"])
            options = options + ["--cases", app.parent / "examples/boards" / (name + ".json")]
        elif options or label == "AD":
            summary = json.loads(cmd("--inspect", filename, *options))
            assert (summary["pads"], summary["vias"]) == (253, 416)
            options = options + ["--cases", app.parent / "examples" / "loop0-cases.json"]
        cmd("--project", filename, *options, "-o", path)
        for i in range(repeat):
            folder = work / f"{label}-{i + 1}"
            out = cmd("--run", path, "-o", folder)
            assert "�" not in out and (folder / "report.html").stat().st_size > 300
            embedded = (
                (folder / "report.html")
                .read_text("utf8")
                .partition('<script type="application/json" id="model">')[2]
                .partition("</script>")[0]
            )
            overview = json.loads(embedded)
            assert len(overview["scenes"]) == 3 and overview["blocks"]
            for case in overview["scenes"]:
                assert case["layers"] and all(
                    layer["mesh"] is not None and layer["values"] is not None for layer in case["layers"]
                )
                if label in EXTRA and case["row"]["amps"] > 0:
                    assert not any("网格" in line for line in case["warnings"]), (label, case["warnings"])
            with (folder / "comparison.csv").open(encoding="utf-8-sig", newline="") as stream:
                rows = list(csv.DictReader(stream))
            assert len(rows) == 3
            for case_number in range(1, 4):
                meta = json.loads((folder / f"case-{case_number:02d}/run.json").read_text("utf8"))
                assert meta["version"] == log["version"], (label, meta["version"], log["version"])
            values = [
                {k: float(v) if v else None for k, v in r.items() if k not in ("case", "worst_load")}
                for r in rows
            ]
            if label in log["cases"]:
                for a, b in zip(values, log["cases"][label], strict=True):
                    for k, v in a.items():
                        assert v == b[k] or math.isclose(v, b[k], abs_tol=1e-7, rel_tol=1e-7)
            log["cases"][label] = values
            assert abs(values[0]["drop_mv"]) < 1e-5
            expected = {"内置": 44.87, "基准": 40, "立创": 4.8859, "AD": 4.88582}
            if label in EXTRA:
                for row, factor in zip(values, [0, 0.5, 1.0], strict=True):
                    assert abs(row["drop_mv"] - expected_drop * factor) < 0.0001, (label, row)
                    assert abs(row["amps"] - 0.1 * factor) < 1e-8, (label, row)
                    assert abs(row["copper_mw"] - row["amps"] * row["drop_mv"]) < 1e-6, (label, row)
            else:
                assert abs(values[-1]["drop_mv"] - expected[label]) < 0.005
            if label == "内置":
                assert abs(values[-1]["peak_c"] - 33.593) < 0.005
            print(label, i + 1, values[-1]["drop_mv"], flush=True)
        check()
    log["runs"] = repeat
    log["sha256_verified"] = True
    (dest / "verified.json").write_text(json.dumps(log, ensure_ascii=False, indent=2), encoding="utf8")


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("executable", type=Path)
    p.add_argument("dest", type=Path)
    p.add_argument("--repeat", default=2, type=int, choices=range(1, 4))
    p.add_argument(
        "--formats",
        action="store_true",
        help="Also run EasyEDA Pro 1, Pro 3, Standard and binary Altium projects",
    )
    args = p.parse_args()
    verify(args.executable, args.dest, args.repeat, args.formats)
