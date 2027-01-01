"""An analogue input chain with a track/hold switch, capacitor and ordinary SAR codes."""

from __future__ import annotations

import numpy as np

from ..board import DesignError
from .edges import interp, mark
from .report import engineering as eng
from .route import wire
from .schema import Field, Model, integer
from .serial import tran
from .waves import fmt


def _clock(start, acquisition, edge):
    """Sample after the gate falls, with breakpoints inside each short aperture."""
    # With equal rise and fall times the effective switch-on time is the
    # acquisition setting. End the falling ramp at the conversion timestamp.
    # Interior PWL knots also resolve settling when the external maximum step
    # (set per sample period) is much longer than the acquisition interval.
    points = [(0.0, 0)]
    for t in start:
        points.append((t - edge, 0))
        points.extend((t + (acquisition - edge) * k / 32, 1) for k in range(33))
        points.append((t + acquisition, 0))
    return "PWL(" + " ".join(fmt(t) + " " + str(level) for t, level in points) + ")"


def run_adc(v, project, cancel):
    rate = v["fs"]
    period = 1 / rate
    acquisition = v["acq"]
    count = v["count"]
    edges = min(1.0e-10, acquisition / 1000)
    if acquisition + edges * 2 >= period:
        raise DesignError("采样窗口要小于采样周期")
    if v["signal"] * count / rate > 400:
        raise DesignError("输入周期过多，请缩短记录或提高采样率")
    first = period
    stop = (count + 1) * period
    start_at = first + np.arange(count) * period
    stop_at = start_at + acquisition
    step = min(period / v["steps"], 1 / (80 * v["signal"]))
    slope = f"SIN({fmt(v['bias'])} {fmt(v['amplitude'])} {fmt(v['signal'])})"
    gate = _clock(start_at, acquisition, edges)
    driver, net = wire(v, "PIN")
    text = [
        *net,
        f"Vs SENSOR 0 {slope}",
        f"R1 SENSOR IN {fmt(v['rs'])}",
        f"Cf IN 0 {fmt(v['cf'])}",
        f"Eamp AMP 0 IN 0 {fmt(v['gain'])}",
        f"Rd AMP {driver} {fmt(v['rd'])}",
        f"Vsample CLK 0 {gate}",
        f".model sample SW(Ron={fmt(v['ron'])} Roff=1e13 Vt=0.5 Vh=0.01)",
        "S1 PIN HOLD CLK 0 sample",
        f"Ch HOLD 0 {fmt(v['ch'])}",
        "Rleak HOLD 0 1e10",
    ]
    c = tran(
        text,
        ["V(SENSOR)", "V(AMP)", "V(PIN)", "V(HOLD)", "I(Rd)", "V(CLK)"],
        "传感器 · 运放与 ADC",
        stop,
        step,
        [
            "传感器经一阶 RC、理想电压增益和输出电阻驱动采样开关。保持电容连续保留前一次电压，以 10 GΩ 等效泄漏。",
            "门控下降沿结束、开关断开后读取保持电容。每个采集窗口内额外设置 32 段时间步。建立误差是保持电压减运放输出。重建值取 ADC 码箱中心。未模拟运放带宽、轨到轨限制、参考电压噪声或 ADC 非线性。",
            "频率检查只针对单正弦输入。超过奈奎斯特频率的分量会混叠。",
        ],
        cancel,
        profile="power_fine" if v.get("_routes") else "analog",
        routes=v.get("_routes"),
    )
    ideal = interp(c, "V(AMP)", stop_at)
    hold = interp(c, "V(HOLD)", stop_at)
    sensor = interp(c, "V(SENSOR)", stop_at)
    vref = v["vref"]
    codes = 2 ** v["bits"]
    lsb = vref / codes
    adc = np.clip(np.floor(hold / lsb), 0, codes - 1).astype(int)
    restored = (adc + 0.5) * lsb
    error = hold - ideal
    under = int(np.sum((hold < 0) | (hold >= vref)))
    failed = int(np.sum(abs(error) > 0.5 * lsb))
    phase_error = restored - sensor * v["gain"]
    alias = float(abs((v["signal"] + 0.5 * rate) % rate - 0.5 * rate))
    enough = rate > 2 * v["signal"]
    peak = float(max(abs(error)))
    peak_codes = peak / lsb
    rms = float(np.sqrt(np.mean(phase_error**2)))
    tau = (v["rd"] + v["ron"]) * v["ch"]
    for i, t in enumerate(stop_at):
        c.events.append(
            {
                "time_s": float(t),
                "index": i,
                "input_v": float(ideal[i]),
                "held_v": float(hold[i]),
                "error_v": float(error[i]),
                "adc": int(adc[i]),
                "estimate_v": float(restored[i]),
            }
        )
    idx = np.searchsorted(stop_at, c.x, side="right") - 1
    c.values["ADC"] = np.where(idx >= 0, adc[np.maximum(idx, 0)], 0).astype(float)
    c.units["ADC"] = "code"
    c.units["V(CLK)"] = "pu"
    c.info.update(
        marker_channel="V(HOLD)",
        visible=["V(SENSOR)", "V(AMP)", "V(HOLD)", "ADC"],
        checks={"settled": failed == 0, "range": under == 0, "nyquist": enough},
        measurements={
            "lsb_v": lsb,
            "peak_acquisition_error_v": peak,
            "peak_error_lsb": peak_codes,
            "bad_samples": failed,
            "clipped": under,
            "alias_hz": alias,
            "total_rms_v": rms,
            "tau_s": tau,
            "min_code": int(min(adc)),
            "max_code": int(max(adc)),
        },
        readings={
            "建立误差 ≤ ½ LSB": mark(failed == 0),
            "输入范围": mark(under == 0),
            "奈奎斯特频率检查": mark(enough),
            "峰值建立误差": eng(peak, "V") + f"   /   {peak_codes:.3f} LSB",
            "建立超差 / 越界样本": f"{failed} / {under}    共 {count} 点",
            "量化步长": eng(lsb, "V"),
            "采样 RC 时间常数": eng(tau, "s"),
            "转换码范围": f"{min(adc)} – {max(adc)}",
            "折叠后频率": eng(alias, "Hz"),
            "含前端滤波的总均方根误差": eng(rms, "V"),
        },
    )
    return c


MODELS = {
    "adc": Model(
        "电机与采样",
        "传感器 · 运放与 ADC",
        "观察滤波、采样电容和量化误差。检查采样保持时间、满量程和混叠。",
        {
            "传感器与前端": {
                "signal": Field("正弦频率", 1000.0, "Hz", 0.01, 1.0e7),
                "amplitude": Field("峰值幅度", 0.6, "V", 0.0, 100.0),
                "bias": Field("直流偏置", 0.825, "V", -100.0, 100.0),
                "rs": Field("滤波电阻", 1000.0, "Ω", 0.01, 1e8),
                "cf": Field("滤波电容", 1e-9, "F", 1e-15, 0.1),
                "gain": Field("放大倍数", 2.0, "", 0.01, 1.0e3),
                "rd": Field("输出电阻", 220.0, "Ω", 0.1, 1.0e8),
            },
            "采样保持": {
                "fs": Field("采样率", 50000.0, "Hz", 1.0, 1e8),
                "acq": Field("采集时间", 500.0e-9, "s", 1.0e-10, 1.0),
                "ron": Field("开关电阻", 200.0, "Ω", 0.1, 1.0e6),
                "ch": Field("保持电容", 20.0e-12, "F", 1.0e-14, 1.0e-5),
            },
            "量化器": {
                "bits": integer("转换位数", 12, 4, 24),
                "vref": Field("参考电压", 3.3, "V", 0.01, 50.0),
                "count": integer("采样次数", 100, 2, 1000),
                "steps": integer("每周期步数", 80, 24, 400),
            },
        },
        run_adc,
    )
}
