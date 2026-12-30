"""Closed-loop GPIO, RC and Schmitt sensing, with separate charge and CPU timings."""

from __future__ import annotations

import math
from functools import partial
from itertools import pairwise

import numpy as np

from ..board import DesignError
from ..signals.capture import Capture
from ..signals.edges import mark
from ..signals.report import engineering as eng
from ..signals.schema import Field, Model, check_abort, choice
from .core import Fe310, Thumb
from .esp import C3Core, Xtensa
from .images import C3, FE, STM, TARGETS, XT, firmware
from .plant import RCNode

CORES = {STM: Thumb, FE: Fe310, XT: Xtensa, C3: C3Core}


def _sampling_limit_ns(tau_ns):
    """Ten sync steps per RC time constant. Only snap round-off at an integer ns."""
    limit = tau_ns / 10
    nearest = round(limit)
    # Unit conversion and R*C*1e9 can round an exact boundary down.
    # Use the same limit for diagnostics, CSV and the actual comparison.
    return nearest if abs(tau_ns - 10 * nearest) <= 4 * math.ulp(tau_ns) else limit


def signals(log, end, step, tau, vdd, resistance, others=()):
    # Add exact sample and transition times and the left limit of digital jumps.
    n = max(1000, min(60000, math.ceil(end / min(tau / 40, step))))
    t = np.linspace(0, end, n + 1)
    edges = np.array([t0 for t0, c, _ in (*log, *others)], dtype=float)
    t = np.unique(np.concatenate((t, edges, np.maximum(0, edges - 0.001))))

    def logic(kind):
        updates = [(0, 0)] + [(t0, v) for t0, c, v in log if c == kind]
        x, y = np.array(updates, dtype=float).T
        return y[np.searchsorted(x, t, side="right") - 1]

    out = logic("out")
    level = np.zeros_like(out)
    starts = np.r_[0, np.flatnonzero(np.diff(out)) + 1, len(t)]
    voltage = 0
    for i, j in pairwise(starts):
        level[i:j] = out[i] + (voltage - out[i]) * np.exp(-(t[i:j] - t[i]) / tau)
        if j < len(t):
            voltage = out[i] + (voltage - out[i]) * math.exp(-(t[j] - t[i]) / tau)
    traces = {
        "V(OUT)": out * vdd,
        "V(C)": level * vdd,
        "V(IN)": logic("in") * vdd,
        "V(ACK)": logic("mark") * vdd,
        "I(R)": (out - level) * vdd / resistance,
    }
    return t * 1e-9, traces


def analyze(log, tau, end, step, pins, x, values, enabled):
    def first(name, level, after=0):
        return next((t for t, c, v in log if c == name and v == level and t >= after), None)

    def diff(a, b):
        return None if a is None or b is None else (b - a) * 1e-9

    start = first("out", 1)
    hit = first("cross", 1)
    seen = first("in", 1)
    stop = first("out", 0)
    ack = first("mark", 1)
    missed = sum(c == "miss" for t, c, v in log)
    ordered = (
        all(q is not None for q in (start, hit, seen, stop, ack)) and start < hit <= seen <= stop <= ack
    )
    closed = bool(enabled and ordered and not missed)
    limit = _sampling_limit_ns(tau)
    mea = dict(
        first_out_s=diff(0, start),
        first_cross_s=diff(0, hit),
        charge_s=diff(start, hit),
        input_s=diff(0, seen),
        input_delay_s=diff(hit, seen),
        response_s=diff(seen, ack),
        stop_s=diff(0, stop),
        pulse_s=diff(start, stop),
        cycles=sum(c == "mark" and v for t, c, v in log),
        missed=missed,
        tau_s=tau * 1e-9,
        end_s=end * 1e-9,
        step_s=step * 1e-9,
        max_step_s=limit * 1e-9,
    )
    checks = dict(started=start is not None, feedback=closed, sampling=not missed and step <= limit)
    out, sense, marker = pins
    events = []
    for t, c, val in log:
        action, pin = {
            "reset": ("复位", "CPU"),
            "irq": ("进入中断", f"IRQ {val}"),
            "out": ("开始充电" if val else "停止充电", out),
            "cross": ("越过高门限" if val else "越过低门限", "C"),
            "in": ("输入上升沿" if val else "输入下降沿", sense),
            "mark": ("固件响应" if val else "再次启动", marker),
            "miss": ("采样遗漏", sense),
        }[c]
        events.append(
            dict(
                time_s=t * 1e-9,
                action=action,
                pin=pin,
                logic=val if c not in ("reset", "irq") else "",
                node_v=float(np.interp(t * 1e-9, x, values["V(C)"])),
            )
        )
    return mea, checks, events


def timing(v):
    if not 0 < v["low"] < v["high"] < 100:
        raise DesignError("低门限需要小于高门限，且两者均在 0% 和 100% 之间")
    end = round(v["duration"] * 1e9)
    step = round(v["dt"] * 1e9)
    if not 4 <= end / step <= 50000 or abs(v["dt"] * 1e9 - step) > 1e-5:
        raise DesignError("同步步长为整数纳秒，实验区间需要 4 至 50000 个同步点")
    return end, step


def run(v, project, cancel, *, target):
    check_abort(cancel)
    end, step = timing(v)
    route = v.get("_routes", {}).get("RC", {})
    resistance = v["r"] + v["driver"] + route.get("r_ohm", 0)
    capacitance = v["c"] + route.get("c_f", 0)
    tau = resistance * capacitance * 1e9
    enabled = v["feedback"] == "connected"
    high = v["high"] / 100
    low = v["low"] / 100
    node = RCNode(tau, low, high, enabled)
    code, entry, meta = firmware(target, v.get("_elf"))
    warnings = [
        "OUT 通过串联电阻给 C 充电。IN 按上下门限判定，ACK 由固件写出。按实际输出时刻分段求解一阶 RC。",
        "虚拟指令时钟和中断延时仅适用于当前模型。未模拟完整芯片、驱动限流、输入噪声或亚稳态。",
    ]
    if target == STM:
        warnings.append("SysTick 使用 72 MHz 虚拟时钟，PA0 使用 EXTI0 和 NVIC。")
    elif target == FE:
        warnings.append("FE310 使用 Renode 平台的 62 MHz CLINT，GPIO18 走 PLIC 26 号中断。")
    if target in (C3, XT):
        warnings.append(
            "单核运行 IRAM 裸机程序，GPIO4 中断。C3 以虚拟 cycle 计时，Xtensa 使用 40 MHz CCOUNT。未启动引导加载器、射频和第二个核。"
        )
    if v["backend"] == "picsimlab":
        from .picsimlab import simulate

        log, extra = simulate(target, code, entry, node, end, step, cancel)
        engine = "PICSimLab 0.9.3 · QEMU"
        warnings.append("引脚按 QEMU 虚拟时钟更新，使用指令计时。报告列出同步回调最大延迟。")
    elif v["backend"] == "renode":
        from .renode import simulate

        log, extra = simulate(target, code, entry, node, end, step, cancel)
        engine = "Renode 1.17.1"
        if target == FE:
            warnings.append(
                "虚拟 CPU 暂停时短暂打开 GPIO18 的模型写权限，注入输入后恢复并核对。仅按输出寄存器写入记录驱动。"
            )
    else:
        core = CORES[target](target, code, entry, node)
        log, extra = core.simulate(end, step, cancel)
        engine = "Simulform · " + {STM: "Thumb", FE: "RV32", XT: "Xtensa", C3: "RV32"}[target]
        warnings.append(
            f"内置内核只实现配套固件用到的指令与外设。每条指令 {core.period} ns，不计异常入栈、总线等待和缓存。"
        )
    check_abort(cancel)
    x, values = signals(log, end, step, tau, v["vdd"], resistance)
    m, checks, events = analyze(log, tau, end, step, target.pins, x, values, enabled)
    m.update(extra)
    m["analytic_s"] = -tau * 1e-9 * math.log1p(-high)
    if not enabled:
        warnings.append("已断开 IN 反馈。电容电压继续计算，CPU 输入保持低电平。此工况不能记为闭环通过。")
    elif not checks["feedback"]:
        warnings.append("未观测到完整的充电、输入、关断和响应标志。请检查仿真时长、步长、引脚与固件。")
    if not checks["sampling"]:
        warnings.append("同步间隔过大或发现漏采，请减半步长后再验证。")
    if route:
        warnings.append("此处只计入慢沿 RC 的铜线电阻与对地电容。元件电容请扣除走线贡献。")
    readings = {
        "闭环反馈": mark(checks["feedback"]) if enabled else "已断开",
        "上升至高门限": eng(m["charge_s"], "s") + "    理论 " + eng(m["analytic_s"], "s"),
        "过门限 → 输入": eng(m["input_delay_s"], "s"),
        "输入 → 响应标志": eng(m["response_s"], "s"),
        "首次输出脉宽": eng(m["pulse_s"], "s"),
        "响应次数 / 漏采区间": str(m["cycles"]) + " / " + str(m["missed"]),
        "同步步长": (
            f"{eng(m['step_s'], 's')} / 上限 {eng(m['max_step_s'], 's')}   {mark(checks['sampling'])}"
        ),
        "启动输出": mark(checks["started"]),
        "OUT / IN / ACK": "  /  ".join(target.pins),
        "有效电阻 / 电容": eng(resistance, "Ω") + "  /  " + eng(capacitance, "F"),
        "处理器": target.name + "   ·   " + engine,
        "固件": meta["name"] + "   ·   " + meta["sha256"][:12],
    }
    if "slip_ns" in m:
        readings["最大时钟偏差"] = eng(m["slip_ns"] * 1e-9, "s")
        if m["slip_ns"] >= step:
            checks["clock"] = False
            warnings.append("虚拟时钟偏差超过同步步长，请放大步长后重算并核对边沿。")
    return Capture(
        "time",
        x,
        values,
        {k: "A" if k.startswith("I(") else "V" for k in values},
        info=dict(
            engine=engine,
            measurements=m,
            checks=checks,
            readings=readings,
            warnings=warnings,
            pins=target.pins,
            firmware=meta,
            marker_channel="V(C)",
            visible=["V(OUT)", "V(C)", "I(R)"],
            focus=[m["first_out_s"], m["first_cross_s"]] if m["charge_s"] else None,
            thresholds={"V(C)": [v["vdd"] * f for f in (low, high)]},
        ),
        events=events,
    )


def model(target):
    out, sense, flag = target.pins
    return Model(
        "固件联调",
        target.name,
        f"{out} 驱动 RC，{sense} 触发输入中断，{flag} 标出响应。改变电容后比较输出脉宽。",
        {
            "固件与引脚": {
                "backend": choice(
                    "虚拟芯片",
                    "local",
                    {
                        "local": "内置演示内核",
                        **(
                            {"renode": "Renode 1.17.1"}
                            if target in (FE, STM)
                            else {"picsimlab": "PICSimLab 0.9.3"}
                        ),
                    },
                ),
                "feedback": choice("输入反馈", "connected", {"connected": "接通", "open": "断开"}),
                "vdd": Field("引脚电压", 3.3, "V", 0.1, 5.5),
            },
            "外接电路": {
                "r": Field("串联电阻", 1000.0, "Ω", 1, 1e8),
                "c": Field("对地电容", 100e-9, "F", 1e-12, 1e-2),
                "driver": Field("输出内阻", 0.0, "Ω", 0, 1e5),
                "high": Field("高门限", 50.0, "%", 0.1, 99.9),
                "low": Field("低门限", 30.0, "%", 0.1, 99.9),
            },
            "时间同步": {
                "duration": Field("仿真时长", 500e-6, "s", 100e-9, 0.1),
                "dt": Field("步长", 500e-9, "s", 10e-9, 0.01),
            },
        },
        partial(run, target=target),
    )


MODELS = {k: model(t) for k, t in TARGETS.items()}
