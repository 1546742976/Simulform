"""Exercise the built-in parameter sweeps in a development environment with ngspice.

Run python -m scripts.verify_sweeps [--output output/validation/sweeps.json].
No board, external firmware or Touchstone file is required.
"""

from __future__ import annotations

import argparse
import math
import sys
from copy import deepcopy
from itertools import combinations
from pathlib import Path

import numpy as np

# Also allow python scripts/verify_sweeps.py from an uninstalled source tree.
if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from simulform import __version__
from simulform.project import write_json
from simulform.signals.lab import TITLES, recipe, run_lab
from simulform.signals.ngspice import find_engine
from simulform.signals.sweep import PREFERRED, parameters, run_cases
from simulform.signals.sweep_results import common_traces, overlay, readings

DEFAULT_OUTPUT = Path("output/validation/sweeps.json")


def require(ok, message):
    if not ok:
        raise AssertionError(message)


def changed_trace(cases):
    """Compare physical traces on their shared grid, not adaptive solver sample counts."""
    traces = common_traces(cases)
    require(traces, "缺少共同通道")
    for name in traces:
        graph = overlay(cases, name)
        require(len(graph.lines) == len(cases), f"{name} 缺少工况")
        require(len(graph.x) >= (1 if graph.axis == "point" else 2), f"{name} 共同区间不足")
        require(np.isfinite(graph.x).all() and np.all(np.diff(graph.x) > 0), f"{name} 横坐标无效")
        y = np.stack([line for line, _ in graph.lines.values()])
        require(y.shape == (len(cases), len(graph.x)) and np.isfinite(y).all(), f"{name} 采样值无效")
        unit = next(iter(graph.lines.values()))[1]
        # Do not accept solver round-off or different sampling grids as a change.
        floor = max(1e-13, float(np.max(np.abs(y))) * 1e-4)
        deltas = {
            f"{i + 1}-{j + 1}": float(np.max(np.abs(y[i] - y[j])))
            for i, j in combinations(range(len(cases)), 2)
        }
        if min(deltas.values()) > floor:
            return {
                "trace": name,
                "unit": unit,
                "axis": graph.axis,
                "points": len(graph.x),
                "floor": floor,
                "max_abs_delta": max(deltas.values()),
                "pair_max_abs_delta": deltas,
            }
    raise AssertionError("没有一条共同曲线能区分每对工况")


def changed_readings(cases, trace):
    """Use the same readings as the comparison table, including circuit statistics."""
    rows = [readings(case) for case in cases]
    shared = [
        k
        for k in rows[0]
        if k not in {"计算引擎", "原始采样点"} and all(k in row and row[k] not in ("", "—") for row in rows)
    ]
    if cases[0].data["type"] == "circuit":
        # For an ideal source its sampled peak may move slightly on adaptive
        # time grids. Report the response of the selected load channel.
        channel = trace.removesuffix(" 幅值").removesuffix(" 相位")
        shared = [k for k in shared if k.startswith(channel + " · ")]
        shared.sort(key=lambda k: not k.endswith(("−3 dB 频率", "有效值", "工作点")))
    different = [k for k in shared if len({row[k] for row in rows}) > 1]
    require(different, "缺少随参数变化的可读指标")
    # Keep one or more examples that distinguish the runs without copying the full report.
    selected = []
    for key in sorted(different, key=lambda k: -len({r[k] for r in rows})):
        selected.append(key)
        if len({tuple(row[k] for k in selected) for row in rows}) == len(rows):
            break
    else:
        raise AssertionError("比较表的读数无法区分所有工况")
    return [{k: row[k] for k in selected} for row in rows]


def verify_lab(name):
    base = recipe(name)
    original = deepcopy(base)
    options = parameters(base)
    if base["type"] == "circuit":
        # The MOS fixture names its load RL.
        key = next((k for k in ("R1", "C1", "RL") if k in options), None)
    else:
        key = PREFERRED.get(name)
    require(key in options, f"首选扫描项不可用 {key}")
    param = options[key]
    suggestion = param.suggestion()
    cases = param.vary(base, suggestion)
    require(len({c.value for c in cases}) == len(cases) >= 2, "建议值重复或不足")
    require(any(math.isclose(c.value, param.value, rel_tol=1e-12) for c in cases), "缺少原始工况")
    require(base == original, "构造工况改写了原始实验")
    inputs = [deepcopy(c.data) for c in cases]
    run_cases(cases)
    require(base == original, "计算改写了原始实验")
    failures = [f"{c.label} {c.error or '没有结果'}" for c in cases if c.error or c.capture is None]
    require(not failures, "，".join(failures))
    require(len({id(c.capture) for c in cases}) == len(cases), "多个工况复用了同一个结果")
    for c, snapshot in zip(cases, inputs, strict=True):
        require(c.data == snapshot, f"{c.label} 计算改写了工况输入")
        applied = parameters(c.data)[key].value
        require(math.isclose(applied, c.value, rel_tol=1e-12), f"{c.label} 参数未写入工况")
    change = changed_trace(cases)
    readings_by_case = changed_readings(cases, change["trace"])
    return {
        "title": TITLES[name],
        "parameter": key,
        "unit": param.spec.unit,
        "suggestion": suggestion,
        "engine": cases[0].capture.info["engine"],
        "change": change,
        "cases": [
            {
                "index": c.index,
                "value": c.value,
                "label": c.label,
                "status": c.status,
                "checks": c.capture.info.get("checks", {}),
                "readings": row,
            }
            for c, row in zip(cases, readings_by_case, strict=True)
        ],
    }


def probe(name, **params):
    source = recipe(name)
    source["config"]["params"].update(params)
    return run_lab(source)


def controls():
    """Repeat physical counterexamples separately from the suggested-value sweeps."""
    spi = probe("spi", clock_cap=2.5e-9)
    peak = float(spi.values["V(SCK)"].max())
    checks = spi.info["checks"]
    require(checks["data"] and not checks["electrical"] and peak < 0.7 * 3.3, "SPI 时钟幅度漏报")
    fast = probe("can", length=100, rate=1e6, rxrate=1e6)
    slow = probe("can", length=100, rate=5e5, rxrate=5e5)
    m = fast.info["measurements"]
    require(m["crc"] and m["rx_ack_v"] > 0.9 and m["tx_ack_v"] < 0.5, "CAN 两端 ACK 电压异常")
    require(not fast.info["checks"]["ack"] and slow.info["checks"]["ack"], "CAN 回执未按发送时刻判断")
    adc = []
    for ns, settled in ((69.7, False), (70, True)):
        c = probe("adc", count=2, amplitude=0, acq=ns * 1e-9)
        error = c.info["measurements"]["peak_error_lsb"]
        require(c.info["checks"]["settled"] == settled == (error <= 0.5), "ADC 建立时间判定异常")
        adc.append({"acquisition_ns": ns, "error_lsb": error, "settled": settled})
    motor = probe("threephase", cycles=2, emf=2)
    idle = motor.x < 1 / 20000
    amps = max(float(np.max(abs(motor.values[f"I(L{leg})"][idle]))) for leg in "ABC")
    require(amps < 1e-6, "三相启动前已有绕组电流")
    return {
        "spi_clock_peak_v": peak,
        "can_1M_rx_ack_v": m["rx_ack_v"],
        "can_1M_tx_ack_v": m["tx_ack_v"],
        "can_500k_tx_ack_v": slow.info["measurements"]["tx_ack_v"],
        "adc": adc,
        "threephase_idle_peak_a": amps,
    }


def main():
    parser = argparse.ArgumentParser(description="全量核验内置实验的建议扫描值、对照曲线和读数")
    parser.add_argument("--output", type=Path, default=DEFAULT_OUTPUT)
    args = parser.parse_args()
    labs = {}
    errors = {}
    report = {"version": __version__, "registered": len(TITLES), "labs": labs, "errors": errors}
    try:
        find_engine()
        require(len(TITLES) >= 42, "内置实验注册数少于 42")
    except (ValueError, AssertionError) as exc:
        errors["setup"] = str(exc)
    else:
        for name in TITLES:
            try:
                lab = verify_lab(name)
                labs[name] = lab
                print(name, lab["parameter"], lab["change"]["trace"], flush=True)
            except (AssertionError, ValueError, RuntimeError, OSError, TypeError, KeyError) as exc:
                errors[name] = str(exc)
        try:
            report["controls"] = controls()
        except (AssertionError, ValueError, RuntimeError, OSError, TypeError, KeyError) as exc:
            errors["controls"] = str(exc)
    cases = [case for lab in labs.values() for case in lab["cases"]]
    report.update(
        passed=not errors and len(labs) == len(TITLES),
        verified=len(labs),
        cases=len(cases),
        cases_with_failed_checks=sum(any(v is False for v in case["checks"].values()) for case in cases),
    )
    write_json(args.output, report)
    for name, error in errors.items():
        print(name, error, file=sys.stderr)
    print(f"{len(labs)}/{len(TITLES)} 个实验，{len(cases)} 组扫描，报告 {args.output}")
    return int(not report["passed"])


if __name__ == "__main__":
    raise SystemExit(main())
