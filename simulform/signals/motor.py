"""PWM switching bridges with winding dynamics, freewheel paths and fault checks."""

from __future__ import annotations

import math

import numpy as np

from ..board import DesignError
from .capture import uniform_metrics
from .edges import edges, mark
from .report import engineering as eng
from .schema import Field, Model, choice, integer
from .serial import tran
from .waves import fmt


def pwm(v, project, cancel):
    return bridge(v, False, cancel)


def three_phase(v, project, cancel):
    return bridge(v, True, cancel)


def bridge(v, three, cancel):
    freq = v["freq"]
    period = 1.0 / freq
    phases = "ABC" if three else "A"
    cycles = v["cycles"]
    delay = v["dead"]
    turnoff = v["turnoff"]
    slew = v["edge"]
    if three and v["electric"] > freq / 6:
        raise DesignError("每个电周期至少使用 6 个载波周期")
    stop = period * (cycles + 1)
    start = period
    ro = fmt(v["ron"])
    rail = v["dc"]
    body = [
        f"Vs SUPPLY 0 {fmt(rail)}",
        f"Rbus SUPPLY BUS {fmt(v['rbus'])}",
        ".model FW D(IS=1n N=1.2 RS=0.02 Cjo=10p)",
    ]
    events = []
    for k, x in enumerate(phases):
        angle = -k * 2 * math.pi / 3
        high = []
        low = []
        for n in range(cycles):
            if three:
                d = 0.5 + 0.5 * v["mod"] * math.sin(
                    2 * math.pi * v["electric"] * (n + 0.5) * period + angle
                )
            else:
                d = v["duty"] / 100.0
            if min(d, 1.0 - d) * period <= max(turnoff, delay) + 2 * slew:
                raise DesignError("脉宽不足以容纳开关过程，请减小调制度、死区或开关延迟")
            mid = start + (n + 0.5) * period
            a, b = mid - 0.5 * period * d, mid + 0.5 * period * d
            high.extend([(a + delay, 1), (b + turnoff, 0)])
            low.extend([(a + turnoff, 0), (b + delay, 1)])
            for t, kind in [(a, "低 → 高"), (b, "高 → 低")]:
                events.append(
                    {
                        "time_s": t + delay,
                        "phase": x,
                        "event": kind,
                        "free_s": delay - turnoff - slew,
                        "overlap_s": max(0.0, turnoff + slew - delay),
                    }
                )
        body += [
            f"Vh{x} G{x}H 0 " + edges(0, high, slew),
            f"Vl{x} G{x}L 0 " + edges(1, low, slew),
            f"Yh{x} BUS {x} G{x}H 0 {ro}",
            f"Yl{x} {x} 0 G{x}L 0 {ro}",
            f"Dh{x} {x} BUS FW",
            f"Dl{x} 0 {x} FW",
            f"R{x} {x} W{x} {fmt(v['r'])}",
            f"L{x} W{x} E{x} {fmt(v['l'])}",
        ]
        if three:
            # A delayed SIN holds offset + amplitude*sin(phase) before TD.
            # Cancel that initial level, then restore it in series at startup.
            initial = v["emf"] * math.sin(angle)
            node = f"OFFSET{x}" if initial else "STAR"
            body.append(
                f"Ve{x} E{x} {node} SIN({fmt(-initial)} {fmt(v['emf'])} {fmt(v['electric'])} "
                f"{fmt(start)} 0 {fmt(math.degrees(angle))})"
            )
            if initial:
                body.append(f"Voffset{x} {node} STAR " + edges(0, [(start, initial)], slew))
        else:
            body.append("VeA EA 0 " + edges(0, [(start, v["emf"])], slew))
    if three:
        body.append("Rneutral STAR 0 1e10")
        probes = ["I(LA)", "I(LB)", "I(LC)", "I(Rbus)", "V(A,B)", "V(B,C)", "V(C,A)", "V(BUS)"]
    else:
        probes = ["V(A)", "V(BUS)", "I(LA)", "I(Rbus)"]
    probes += ["V(GAH)", "V(GAL)", "I(YhA)", "I(YlA)"]
    for x in phases[1:]:
        probes.extend([f"I(Yh{x})", f"I(Yl{x})"])
    title = "三相 SPWM · 星形绕组" if three else "PWM · 同步半桥"
    notes = [
        "互补开关按控制电平线性改变通道电导。每只开关带续流二极管。开关驱动 GAH、GAL 是 0 到 1 的归一化指令。输入串联电阻限制直通电流。",
        "死区从旧管关断命令算起。实际空档 = 设定死区 − 关断延迟 − 电导过渡时间。负值表示上下管有重叠，不能据此确定实物安全裕量。",
        "绕组为串联电阻、电感与给定反电动势。未计算转子机械响应、磁饱和、互感、母线去耦、走线电感或结温。",
    ]
    if three:
        notes.append(
            "三相正弦参考相差 120°，每个载波中点更新一次占空比，星点浮置。首个载波期间反电动势为零，随后在一次电导过渡时间内接入初相电压，并按给定电频率运行。"
        )
    c = tran(body, probes, title, stop, period / v["steps"], notes, cancel, v["precision"])
    mask = c.x >= start
    x = c.x[mask]
    i = c.values["I(LA)"][mask]
    bus = c.values["I(Rbus)"][mask]
    ia = i[x >= stop - period]
    hi = float(bus.max())
    peak = float(np.max(np.abs(bus)))
    rms = uniform_metrics(x, i)["rms"]
    loss = sum(uniform_metrics(x, c.values[f"I(L{leg})"][mask])["rms"] ** 2 * v["r"] for leg in phases)
    gap = delay - turnoff - slew
    overlap = max(0.0, -gap)
    both = max(
        float(np.maximum(np.minimum(c.values[f"I(Yh{leg})"], c.values[f"I(Yl{leg})"]), 0.0).max())
        for leg in phases
    )
    winding = float(np.max(np.abs(i)))
    pp = float(np.ptp(ia))
    mean = uniform_metrics(x[x >= stop - period], ia)["mean"]
    c.events = sorted(events, key=lambda q: q["time_s"])
    c.info.update(
        marker_channel="I(Rbus)",
        checks={"nonoverlap": gap >= -1e-15, "bus_peak": peak <= v["limit"]},
        measurements={
            "peak_bus_a": peak,
            "positive_peak_a": hi,
            "avg_bus_a": uniform_metrics(x, bus)["mean"],
            "ripple_a": pp,
            "last_mean_a": mean,
            "coil_rms_a": rms,
            "coil_peak_a": winding,
            "cross_current_a": both,
            "overlap_s": overlap,
            "gap_s": gap,
            "coil_loss_w": loss,
        },
        readings={
            "上下管无重叠": mark(gap >= -1e-15),
            "母线电流检查": mark(peak <= v["limit"]),
            "实际空档 / 重叠": eng(max(gap, 0.0), "s") + " / " + eng(overlap, "s"),
            "母线电流峰值 / 限值": eng(peak, "A") + " / " + eng(v["limit"], "A"),
            "上下管同向电流峰值": eng(both, "A"),
            "末周期 A 相平均电流": eng(mean, "A"),
            "末周期 A 相纹波": eng(pp, "A"),
            "A 相有效电流": eng(rms, "A"),
            "绕组总铜损": eng(loss, "W"),
        },
    )
    if three:
        imbalance = float(np.max(np.abs(sum(c.values[f"I(L{leg})"] for leg in phases))))
        c.info["measurements"]["star_error_a"] = imbalance
        c.info["readings"]["三相电流和最大绝对值"] = eng(imbalance, "A")
    for gate in ("V(GAH)", "V(GAL)"):
        c.units[gate] = "pu"
    return c


GROUP = "电机与采样"
switch = {
    "dead": Field("设定死区", 500e-9, "s", 0.0, 0.01),
    "turnoff": Field("关断延迟", 120e-9, "s", 0.0, 0.01),
    "edge": Field("电导过渡", 40e-9, "s", 1e-10, 0.005),
    "ron": Field("导通电阻", 0.025, "Ω", 0.0001, 10.0),
    "limit": Field(
        "母线限值", 12.0, "A", 0.001, 50000.0, tip="用于标出异常的自定义峰值，不是实体器件额定值"
    ),
}
power = {
    "dc": Field("母线电压", 12.0, "V", 0.5, 1000.0),
    "rbus": Field("电源内阻", 0.06, "Ω", 0.0001, 1e3),
    "r": Field("每相电阻", 2.0, "Ω", 1e-4, 1.0e4),
    "l": Field("每相电感", 0.0002, "H", 1.0e-8, 10.0),
    "emf": Field("反电动势", 0.0, "V", 0.0, 500.0),
}
freq = Field("PWM 频率", 20000.0, "Hz", 10.0, 2e6)
quality = {
    "steps": integer("每周期步数", 120, 50, 1200),
    "precision": choice("积分误差", "power", {"power": "常规", "power_fine": "加严复核"}),
}
MODELS = {
    "pwm": Model(
        GROUP,
        "PWM · 同步半桥",
        "查看续流、绕组纹波和上下管重叠。把死区改成 50n，观察母线尖峰。",
        {
            "PWM 指令": {
                "freq": freq,
                "duty": Field("占空比", 50.0, "%", 1.0, 99.0),
                "cycles": integer("载波周期", 28, 2, 200),
            },
            "开关条件": switch,
            "电源与绕组": power,
            "求解精度": quality,
        },
        pwm,
    ),
    "threephase": Model(
        GROUP,
        "三相 SPWM · 星形绕组",
        "三相桥与星形负载。可调电频率、调制度、开关死区与绕组参数。",
        {
            "三相调制": {
                "freq": freq,
                "electric": Field("电频率", 1000.0, "Hz", 0.01, 5.0e5),
                "mod": Field("调制度", 0.76, "", 0.0, 0.99),
                "cycles": integer("载波周期", 40, 2, 150),
            },
            "开关条件": switch,
            "电源与绕组": power,
            "求解精度": quality,
        },
        three_phase,
    ),
}
