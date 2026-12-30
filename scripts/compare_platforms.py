"""Compare the readbacks produced by verify_bundle --formats and verify_signals."""

from __future__ import annotations

import argparse
import json
import math
from itertools import combinations
from pathlib import Path

from simulform import __version__

from .verify_bundle import EXTRA

BOARDS = ("内置", "基准", "立创", "AD", *EXTRA)
FIELDS = (
    "volts",
    "amps",
    "min_v",
    "drop_mv",
    "copper_mw",
    "loss_mw",
    "max_a_mm2",
    "max_barrel_a_mm2",
    "peak_c",
)


def require(ok, message):
    if not ok:
        raise ValueError(message)


def load(folder):
    def read(name):
        return json.loads((folder / name).read_text("utf8"))

    board = read("verified.json")
    lab = read("signals-verified.json")
    require(board["version"] == lab["version"] == __version__, f"{folder.name} 程序版本不一致")
    require(board["platform"] == lab["os"], f"{folder.name} 平台记录不一致")
    require(board["runs"] >= 2 and board["sha256_verified"] is True, f"{folder.name} 缺少复算或文件校验")
    require(set(board["cases"]) == set(BOARDS), "缺少板图，请使用 --formats")
    for name, cases in board["cases"].items():
        require(len(cases) == 3, f"{name} 缺少工况")
        for row in cases:
            require(set(row) == set(FIELDS), f"{name} 字段缺失")
            for key, value in row.items():
                if value is None and key in ("peak_c", "max_a_mm2", "max_barrel_a_mm2"):
                    continue
                require(type(value) in (float, int) and math.isfinite(value), f"{name} {key} 不是有限值")
    require(len(lab["samples"]) >= 42 and lab["samples"].keys() == lab["checks"].keys(), "实验记录不全")
    require(
        lab["paired"] == {"ab": True, "ba": True, "sampling_ab": True, "sampling_ba": True},
        "双向联调未通过",
    )
    require(set(lab["self_tests"]) == {"board", "spice", "signals", "local"}, "缺少基础自检")
    require(all(type(n) is int and n > 0 for n in lab["samples"].values()), "缺少采样")
    require(all(type(v) is bool for d in lab["checks"].values() for v in d.values()), "实验判据无效")
    return board, lab


def compare(records):
    """Numerical tolerances here measure reproducibility, not hardware accuracy."""
    require(len(records) >= 2, "至少要有两组平台记录")
    first = next(iter(records.values()))[1]
    worst = dict.fromkeys(FIELDS, 0.0)
    max_drop = dict.fromkeys(BOARDS, 0.0)
    for (a, (left, lab)), (b, (right, other)) in combinations(records.items(), 2):
        context = f"{a} / {b}"
        require(lab["checks"] == other["checks"], f"{context} 实验判据不同")
        for name in BOARDS:
            for index, (p, q) in enumerate(zip(left["cases"][name], right["cases"][name], strict=True), 1):
                for field in FIELDS:
                    u, v = p[field], q[field]
                    label = f"{context} {name} 工况 {index} {field}"
                    if u is None or v is None:
                        require(u is v, label + " 数据缺失")
                        continue
                    require(math.isclose(u, v, rel_tol=1e-6, abs_tol=1e-6), f"{label} 差异过大 {u} / {v}")
                    worst[field] = max(worst[field], abs(u - v))
                    if field == "drop_mv":
                        max_drop[name] = max(max_drop[name], abs(u - v))
        for key in ("charge_us", "rise_ns", "pullup_ns"):
            for u, v in zip(lab[key], other[key], strict=True):
                require(math.isclose(u, v, rel_tol=1e-5, abs_tol=1e-5), f"{context} {key} 差异过大")
        for motor in ("pwm", "threephase"):
            for field in ("ripple_a", "peak_bus_a", "coil_rms_a", "coil_loss_w"):
                u, v = (s["motor"][motor][field] for s in (lab, other))
                require(
                    math.isclose(u, v, rel_tol=1e-3, abs_tol=1e-6), f"{context} {motor} {field} 差异过大"
                )
        require(
            math.isclose(lab["rms_v"], other["rms_v"], rel_tol=1e-5, abs_tol=1e-10),
            f"{context} 波形误差读数不一致",
        )
        for name in ("pcie_height_v", "pcie_width_ui", "mixed_delay_s"):
            u, v = lab["advanced"][name], other["advanced"][name]
            require(math.isclose(u, v, rel_tol=1e-5, abs_tol=1e-15), f"{context} {name} 差异过大")
        for name in ("AD", "Pro"):
            u, v = (s["advanced"]["tm10_hz"][name] for s in (lab, other))
            require(abs(u - v) <= 1, f"{context} {name} 天线频率差异超过 1 Hz")

    counts = {k: [lab["samples"][k] for _, lab in records.values()] for k in first["samples"]}
    return {
        "version": __version__,
        "platforms": [board["platform"] for board, _ in records.values()],
        "repeat_counts": {k: board["runs"] for k, (board, _) in records.items()},
        "max_absolute_difference": worst,
        "max_drop_difference_mv": max_drop,
        "experiments": len(counts),
        "verdicts": sum(map(len, first["checks"].values())),
        "triggered": {
            k: [name for name, passed in group.items() if not passed]
            for k, group in first["checks"].items()
            if not all(group.values())
        },
        "different_sample_counts": {k: v for k, v in counts.items() if len(set(v)) > 1},
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("folders", type=Path, nargs="+")
    parser.add_argument("--out", type=Path)
    args = parser.parse_args()
    require(len({f.resolve() for f in args.folders}) == len(args.folders), "请分别选择各平台的结果目录")
    records = {}
    for folder in args.folders:
        board, lab = load(folder)
        require(board["platform"] not in records, "平台标识重复")
        records[board["platform"]] = board, lab
    text = json.dumps(compare(records), ensure_ascii=False, allow_nan=False, indent=2)
    if args.out:
        args.out.write_text(text + "\n", encoding="utf8")
    print(text)


if __name__ == "__main__":
    main()
