"""Align a measured trace by one explicit trigger. Never extrapolate the error."""

from __future__ import annotations

import csv
import hashlib
import re
from pathlib import Path

import numpy as np

from ..board import DesignError
from ..scenario import bounded
from .capture import Capture, crossings, uniform_metrics
from .report import engineering
from .waves import number


def read_trace(path):
    file = Path(path)
    if file.stat().st_size > 8_000_000:
        raise DesignError("参考波形文件不能超过 8 MB")
    samples = []
    with file.open(encoding="utf-8-sig", newline="") as handle:
        rows = csv.reader(handle)
        keys = next(rows, [])
        if len(keys) != 2:
            raise DesignError("第一行请写时间和电压或电流单位，例如 time_us,mV")
        xkey, ykey = (s.strip().lower().replace("µ", "u").replace("μ", "u") for s in keys)
        tm = re.fullmatch(r"time_([munp]?)s", xkey)
        amp = re.fullmatch(r"(?:(voltage|current)_)?([munp]?)(v|a)", ykey)
        if not tm or not amp or (amp[1] and amp[1] != {"a": "current", "v": "voltage"}[amp[3]]):
            raise DesignError("表头需要 time_s、time_ms、time_us 或 time_ns，以及 V、mV、A、mA 等单位")
        sx, sy = number("1" + tm[1]), number("1" + amp[2])
        for i, line in enumerate(rows, 2):
            if not line:
                continue
            if len(line) != 2:
                raise DesignError(f"参考波形第 {i} 行列数不符")
            samples.append([number(line[0]) * sx, number(line[1]) * sy])
            if len(samples) > 50000:
                raise DesignError("参考波形超过 50000 点，请截取分析区间")
    if len(samples) < 2 or np.any(np.diff(np.asarray(samples)[:, 0]) <= 0):
        raise DesignError("参考波形至少需要两个采样点，时间严格递增")
    return {
        "name": file.name,
        "sha256": hashlib.sha256(file.read_bytes()).hexdigest(),
        "unit": amp[3].upper(),
        "samples": samples,
    }


def compare(capture, reference):
    if capture.axis != "time":
        raise DesignError("参考波形只适用于瞬态分析")
    try:
        channel = reference["channel"]
        unit = reference["unit"]
        probe = reference["probe"]
        gain = bounded(reference.get("gain", 1.0), "换算系数", 1e-12, 1e12)
        edge = reference.get("edge", "none")
        threshold = bounded(reference.get("threshold", 0.0), "触发门限", -1e12, 1e12)
        name = reference["name"]
        data = reference["samples"]
        if (
            not isinstance(data, list)
            or not 2 <= len(data) <= 50000
            or not isinstance(probe, str)
            or not probe.strip()
        ):
            raise DesignError("请填写探头设置，并提供 2 至 50000 个参考点")
        a = np.asarray(data, dtype=float)
        if (
            a.shape != (len(data), 2)
            or not np.isfinite(a).all()
            or np.max(np.abs(a)) > 1e20
            or np.any(np.diff(a[:, 0]) <= 0)
        ):
            raise DesignError("对照数据需要两列有限的数值，时间严格递增")
        if (
            not isinstance(channel, str)
            or not isinstance(name, str)
            or capture.units.get(channel) != unit
            or unit not in ("V", "A")
        ):
            raise DesignError("对照通道不存在或单位不一致")
    except (KeyError, TypeError, OverflowError) as e:
        raise DesignError("波形对照记录缺少通道、探头或采样数据") from e
    x = capture.x
    y = capture.values[channel]
    t = a[:, 0]
    z = a[:, 1] * gain
    dt = 0.0
    if edge != "none":
        if edge not in ("rise", "fall"):
            raise DesignError("请选择上升沿、下降沿或使用原始时间轴")
        ref = crossings(t, z, threshold, edge == "rise")
        sim = crossings(x, y, threshold, edge == "rise")
        if not len(sim) or not len(ref):
            raise DesignError("仿真或参考波形未穿过触发门限，请检查方向与门限")
        dt = float(ref[0] - sim[0])
        t = t - dt
    lo = max(x[0], t[0])
    hi = min(x[-1], t[-1])
    if hi <= lo:
        raise DesignError("仿真与参考波形没有重叠区间")
    both = np.union1d(x[(x >= lo) & (x <= hi)], t[(t >= lo) & (t <= hi)])
    expected = np.interp(both, x, y)
    observed = np.interp(both, t, z)
    residual = observed - expected
    stats = uniform_metrics(both, residual)
    full = float(np.ptp(observed))
    details = dict(
        channel=channel,
        unit=unit,
        name=name,
        sha256=reference.get("sha256", ""),
        probe=probe,
        edge=edge,
        threshold=threshold,
        scale=gain,
        sample_rate_hz=float(1.0 / np.median(np.diff(t))),
        samples=len(t),
        lag_s=dt,
        interval_s=[float(lo), float(hi)],
        max_abs=stats["peak"],
        bias=stats["mean"],
        rms=stats["rms"],
        relative_rms=stats["rms"] / full if full > 1e-12 else None,
    )
    capture.info["comparison"] = details
    readings = capture.info.setdefault("readings", {})
    readings.update(
        {
            "对照通道": channel + "  ·  " + name,
            "探头设置": probe,
            "采样率（间隔中位数）": engineering(details["sample_rate_hz"], "Hz"),
            "参考信号滞后": engineering(dt, "s") if edge != "none" else "未做触发校正",
            "对照范围": engineering(lo, "s") + " – " + engineering(hi, "s"),
            "最大绝对误差": engineering(stats["peak"], unit),
            "平均偏差（参考 − 仿真）": engineering(stats["mean"], unit),
            "均方根误差": engineering(stats["rms"], unit),
            "相对参考峰峰值": engineering(100 * stats["rms"] / full, "%")
            if full > 1e-12
            else "参考近似恒定",
        }
    )
    capture.info.setdefault("warnings", []).append(
        "参考波形由用户提供。仅在重叠区间内比较，按分段线性插值对误差积分。探头设置和来源请另行核对。"
    )
    capture.reference = Capture(
        "time",
        both,
        {"仿真": expected, "参考": observed, "参考 − 仿真": residual},
        {k: unit for k in ("仿真", "参考", "参考 − 仿真")},
    )
    return capture
