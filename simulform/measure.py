"""CSV alignment and empirical calibration using independent holdout cases."""

from __future__ import annotations

import csv
import math
from collections import defaultdict
from pathlib import Path

import numpy as np

from .board import DesignError

# Canonical units: V, A, W and degrees Celsius.
UNITS = {
    "V": ("V", 1.0),
    "mV": ("V", 0.001),
    "A": ("A", 1.0),
    "mA": ("A", 0.001),
    "W": ("W", 1.0),
    "mW": ("W", 0.001),
    "C": ("°C", 1.0),
    "°C": ("°C", 1.0),
}
KEYS = ("case", "metric", "point", "value", "unit", "split")


def template(runs):
    for run in runs:
        m = run.meta

        def row(metric, point, unit, m=m):
            return dict(case=m["condition"], metric=metric, point=point, value="", unit=unit, split="test")

        yield row("current", "source", "A")
        yield row("copper", "board", "mW")
        if m["heat"]:
            yield row("peak", "board", "°C")
        for load in m["loads"]:
            yield row("voltage", load["name"], "V")
            yield row("drop", load["name"], "mV")
        for pin in m["probes"]:
            if pin["volts"] is not None:
                yield row("pin", pin["pin"], "V")
            if pin.get("temperature_c") is not None:
                yield row("temperature", pin["pin"], "°C")


def expected(run, metric, point):
    m = run.meta
    if point == "source" and metric == "current":
        return m["source_a"], "A"
    if point == "board":
        if metric == "copper":
            return m["copper_w"], "W"
        if metric == "peak" and m["heat"]:
            return m["heat"]["peak"][2], "°C"
    if metric in ("voltage", "drop"):
        for load in m["loads"]:
            if load["name"] == point:
                return load[metric + "_v"], "V"
    if metric in ("pin", "temperature"):
        items = [p for p in m["probes"] if point in (p["pin"], p["id"])]
        if len(items) == 1:
            val = items[0]["volts" if metric == "pin" else "temperature_c"]
            if val is not None:
                return val, "V" if metric == "pin" else "°C"
    raise DesignError(f"没有对应结果 {metric} / {point}")


def compare(path, runs):
    cases = {r.meta["condition"]: r for r in runs}
    if len(cases) != len(runs):
        raise DesignError("工况名称重复，无法对齐测量数据")
    rows = []
    splits = {}
    with Path(path).open("r", encoding="utf-8-sig", newline="") as stream:
        data = csv.DictReader(stream)
        if not set(KEYS).issubset(data.fieldnames or []):
            raise DesignError("请按模板提供列 " + ", ".join(KEYS))
        for i, r in enumerate(data, 2):
            if not r["value"] or not r["value"].strip():
                continue
            try:
                case, metric, point, value, unit, split = (r[k].strip() for k in KEYS)
                # Round-trip spreadsheet formula guards inserted by write_rows.
                if case not in cases and case.startswith("'") and case[1:] in cases:
                    case = case[1:]
                if len(point) > 1 and point[0] == "'" and point[1] in "=+-@":
                    point = point[1:]
                if case not in cases:
                    raise DesignError("未知或尚未重算的工况 " + case)
                if split not in ("fit", "test"):
                    raise DesignError("split 只接受 fit 和 test")
                if splits.setdefault(case, split) != split:
                    raise DesignError("同一工况不能同时用于校准和验证")
                ref, base = expected(cases[case], metric, point)
                if unit not in UNITS or UNITS[unit][0] != base:
                    raise DesignError("测量单位不匹配 " + unit)
                scale = UNITS[unit][1]
                observed = float(value) * scale
                if not math.isfinite(observed):
                    raise DesignError("读数必须是有限数")
                rows.append(
                    dict(
                        case=case,
                        metric=metric,
                        point=point,
                        split=split,
                        unit=base,
                        measured=observed,
                        simulated=ref,
                        error=ref - observed,
                        relative_pct=100 * (ref - observed) / abs(observed)
                        if abs(observed) > 1.0e-12
                        else None,
                    )
                )
            except (KeyError, ValueError, AttributeError) as ex:
                raise DesignError(f"CSV 第 {i} 行 {ex}") from ex
    if not rows:
        raise DesignError("没有有效读数")
    # Each channel has its own transfer function. Fit data is never scored.
    groups = defaultdict(list)
    for row in rows:
        groups[row["metric"], row["point"]].append(row)
    stats = []
    for (metric, point), items in groups.items():
        fit = [q for q in items if q["split"] == "fit"]
        test = [q for q in items if q["split"] == "test"]
        x = np.array([q["simulated"] for q in fit])
        y = np.array([q["measured"] for q in fit])
        gain, offset = 1.0, 0.0
        if len(fit) > 1 and np.ptp(x) > 1.0e-10:
            gain, offset = map(
                float, np.linalg.lstsq(np.column_stack((x, np.ones(len(x)))), y, rcond=None)[0]
            )
        elif fit:
            offset = float(np.mean(y - x))
        for row in items:
            row["calibrated"] = gain * row["simulated"] + offset
            row["post_error"] = row["calibrated"] - row["measured"]

        def rmse(key, test=test):
            if not test:
                return None
            return math.sqrt(sum(q[key] ** 2 for q in test) / len(test))

        stats.append(
            dict(
                metric=metric,
                point=point,
                unit=items[0]["unit"],
                fit_count=len(fit),
                gain=gain,
                offset=offset,
                test_count=len(test),
                rmse=rmse("error"),
                post_rmse=rmse("post_error"),
            )
        )
    return rows, stats
