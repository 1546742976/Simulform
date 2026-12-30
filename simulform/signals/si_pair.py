"""Two-conductor wave propagation, including unequal access lines.

The coupled regions are diagonal in even/odd coordinates. Unequal launches
and fan-out are diagonal in conductor coordinates. Cascading in one common
basis retains mode conversion and repeated reflections between regions.
"""

from __future__ import annotations

import math
from functools import partial

import numpy as np
from scipy.fft import next_fast_len

from ..board import DesignError
from .capture import Capture, crossings
from .edges import mark
from .report import engineering as eng
from .schema import Field, Model, check_abort, choice, integer
from .si_channel import channel_data, series_terms
from .si_geometry import geometry


def _line(v, i, line, w, loss):
    """Propagate voltage and current from the load end towards the source."""
    if not line.delay:
        return v + line.resistance * i, i
    z, y = series_terms(line, w, *loss)
    phase = np.sqrt(z * y)
    if np.max(phase.real) > 500:
        raise DesignError("损耗超出可计算范围，请缩短走线或检查参数单位")
    ch = np.cosh(phase)[:, None]
    sh = np.divide(np.sinh(phase), phase, out=np.ones_like(phase), where=phase != 0)
    a, b = (z * sh)[:, None], (y * sh)[:, None]
    return ch * v + a * i, b * v + ch * i


def _solve(xp, xn, sections, w, rs, rl, cancel, loss=(0.0, 0.0)):
    # Columns are the two independent unit-voltage states at the far end.
    a = np.ones_like(w, dtype=complex)
    b = np.zeros_like(a)
    vp = np.column_stack((a, b))
    vn = np.column_stack((b, a))
    ip, inn = vp / rl, vn / rl
    for piece in reversed(sections):
        check_abort(cancel)
        if piece.coupled:
            even, ie = _line((vp + vn) * 0.5, (ip + inn) * 0.5, piece.first, w, loss)
            odd, io = _line((vp - vn) * 0.5, (ip - inn) * 0.5, piece.second, w, loss)
            vp, vn = even + odd, even - odd
            ip, inn = ie + io, ie - io
        else:
            vp, ip = _line(vp, ip, piece.first, w, loss)
            vn, inn = _line(vn, inn, piece.second, w, loss)
        if not np.all(np.isfinite(vp)):
            raise DesignError("线路级联数值溢出，请缩短选择区间、检查阻抗和导体损耗")
    a, b = (vp + rs * ip).T
    c, d = (vn + rs * inn).T
    det = a * d - b * c
    if not np.all(np.isfinite(det)) or np.min(np.abs(det)) < 1e-12:
        raise DesignError("耦合线网络病态，请检查端接和截面参数")
    rp = (d * xp - b * xn) / det
    rn = (a * xn - c * xp) / det
    tp = vp[:, 0] * rp + vp[:, 1] * rn
    tn = vn[:, 0] * rp + vn[:, 1] * rn
    return tp, tn, rp, rn


def _sample(v, sections, rs, rl, skew, cancel):
    differential = skew is not None
    skew = skew if differential else 0.0
    # Positive and negative step are half a period apart. Return a window
    # containing only the positive test edge and its immediate reflections.
    delay = sum(max(s.first.delay, s.second.delay) for s in sections)
    rise = v["edge"]
    if abs(skew) > 100 * delay or rise > 100 * delay:
        raise DesignError("边沿或偏斜超过传播时间的 100 倍，请核对单位或增加线长")
    t0 = max(delay * 0.75, rise * 0.5) + max(0.0, -skew)
    window = t0 + max(0.0, skew) + 12 * delay + 2 * rise
    period = 96 * delay + 8 * rise + 4 * abs(skew)
    n = next_fast_len(math.ceil(period / min(rise / 20, delay / 50)), real=True)
    if n > 131072 or n * len(sections) > 4_000_000:
        raise DesignError("线路跨度相对边沿过大，请缩短传输线、减少截面或放慢边沿")
    check_abort(cancel)
    dt = period / n
    size = int(window / dt) + 1
    t = dt * np.arange(n)
    w = 2 * np.pi * np.fft.rfftfreq(n, dt)

    def pulse(start):
        def ramp(x):
            return 0.5 - 0.5 * np.cos(np.pi * np.clip(x / rise, 0, 1))

        return v["voltage"] * (ramp(t - start) - ramp(t - start - period / 2))

    src1 = np.fft.rfft(pulse(t0))
    src2 = np.zeros_like(src1) if not differential else np.fft.rfft(v["voltage"] - pulse(t0 + skew))
    result = _solve(src1, src2, sections, w, rs, rl, cancel)
    out = [np.fft.irfft(q, n=n)[:size] for q in result]
    return t[:size], out, delay, n


def _peak(t, q):
    k = int(np.argmax(np.abs(q)))
    return float(t[k]), float(abs(q[k]))


def run_pair(v, project, cancel, *, differential):
    parts, records, notes = geometry(v, project, cancel)
    representative = max(records, key=lambda part: part["length_mm"])
    ze, zo = representative["even_ohm"], representative["odd_ohm"]
    rs, rl = v["rs"], v["rl"]
    if v["termination"] == "geometric":
        rs = rl = math.sqrt(ze * zo)
    elif v["termination"] == "odd":
        rs = rl = zo
    if len(records) > 1:
        notes.append("奇偶模阻抗和自动匹配值取自最长平行段。实际求解按路径顺序级联全部选定区段。")
    notes.append(
        "两根线的两端分别按相同电阻接地。输入采用半余弦全幅边沿。用周期响应截取一次翻转，单独检查翻转前的残余。未计高频附加损耗。"
    )
    skew = v["skew"] if differential else None
    t, (tp, tn, rp, rn), delay, n = _sample(v, parts, rs, rl, skew, cancel)

    def dc(line):
        r = sum(getattr(s, line).resistance for s in parts)
        return v["voltage"] * rl / (rs + r + rl)

    high_p = dc("first")
    high_n = dc("second") if differential else 0.0
    residual = float(max(abs(rp[0]), abs(rn[0] - high_n)))
    m = dict(
        even_ohm=ze,
        odd_ohm=zo,
        differential_ohm=2 * zo,
        common_ohm=ze * 0.5,
        coupling_l=representative["kl"],
        coupling_c=representative["kc"],
        even_delay_s=sum(q["even_delay_s"] for q in records),
        odd_delay_s=sum(q["odd_delay_s"] for q in records),
        coupled_length_mm=sum(q["length_mm"] for q in records),
        gap_mm=representative["gap_mm"],
        n_sections=len(records),
        source_ohm=rs,
        load_ohm=rl,
        initial_residual_v=residual,
        fft_samples=n,
        sample_s=float(t[1]),
    )
    readings = {}
    checks = dict(settled=residual < 0.001 * v["voltage"])
    if not checks["settled"]:
        notes.append("翻转前残差超过开路幅度的 0.1%。反射持续过久，请改善端接后再判断。")
    if differential:
        diff = rp - rn
        common = (rp + rn) * 0.5 - 0.5 * high_n
        p = crossings(t, rp, 0.5 * high_p)
        q = crossings(t, rn, 0.5 * high_n, False)
        z = crossings(t, diff, 0)
        tp50, tn50 = (float(a[0]) if len(a) else None for a in (p, q))
        measured = tn50 - tp50 if tp50 is not None and tn50 is not None else None
        cross = float(z[0]) if len(z) else None
        peak_time, peak = _peak(t, common)
        m.update(
            rx_skew_s=measured,
            tx_skew_s=skew,
            p50_s=tp50,
            n50_s=tn50,
            diff_cross_s=cross,
            common_peak_v=peak,
            common_peak_s=peak_time,
        )
        checks.update(
            single_transition=len(p) == len(q) == len(z) == 1,
            skew=measured is not None and abs(measured) <= v["budget"] + 1e-15,
        )
        readings.update(
            {
                "接收偏斜 N − P": eng(measured, "s") + "    " + mark(checks["skew"]),
                "发射偏斜 / 接收预算": eng(skew, "s") + "  /  " + eng(v["budget"], "s"),
                "P 上升 / N 下降至 50%": eng(tp50, "s") + "  /  " + eng(tn50, "s"),
                "差模过零时刻": eng(cross, "s"),
                "共模变化峰值": eng(peak, "V"),
                "P / N / 差模过门限次数": (
                    f"{len(p)}  /  {len(q)}  /  {len(z)}    " + mark(checks["single_transition"])
                ),
            }
        )
        values = {
            "V(P)": rp,
            "V(N)": rn,
            "V(DIFF)": diff,
            "V(CM)": common,
            "V(P_TX)": tp,
            "V(N_TX)": tn,
            "I(P)": rp / rl,
            "I(N)": rn / rl,
        }
        visible = ["V(P)", "V(N)", "V(DIFF)", "V(CM)"]
        events = [
            dict(time_s=t0, event=name)
            for t0, name in (
                (tp50, "P 上升至 50%"),
                (tn50, "N 下降至 50%"),
                (cross, "差分过零"),
                (peak_time, "共模变化峰值"),
            )
            if t0 is not None
        ]
        focus = sorted([tp50, tn50]) if measured is not None and abs(measured) > 1e-15 else None
        notes.append(
            "V(CM) 为接收端两线平均电压相对初始稳态的变化量。取各自最终或初始高电平的 50% 测偏斜。正值表示 N 较晚。"
        )
        if not checks["single_transition"]:
            notes.append("至少一条波形缺少预期门限或多次穿越。偏斜仅按首次正确方向穿越报告。")
    else:
        nt, next_peak = _peak(t, tn)
        ft, fext_peak = _peak(t, rn)
        m.update(next_peak_v=next_peak, fext_peak_v=fext_peak, next_time_s=nt, fext_time_s=ft)
        checks["next"] = next_peak <= v["limit"]
        checks["fext"] = fext_peak <= v["limit"]
        readings.update(
            {
                "近端串扰 NEXT": eng(next_peak, "V") + "    " + mark(checks["next"]),
                "远端串扰 FEXT": eng(fext_peak, "V") + "    " + mark(checks["fext"]),
                "自定串扰上限": eng(v["limit"], "V"),
                "近端 / 远端峰值时刻": eng(nt, "s") + "  /  " + eng(ft, "s"),
            }
        )
        values = {
            "V(NEXT)": tn,
            "V(FEXT)": rn,
            "V(TX)": tp,
            "V(RX)": rp,
            "I(NEAR)": tn / rs,
            "I(FAR)": rn / rl,
        }
        visible = ["V(NEXT)", "V(FEXT)"]
        events = [
            dict(time_s=nt, event="近端峰值", input_v=next_peak),
            dict(time_s=ft, event="远端峰值", input_v=fext_peak),
        ]
        focus = sorted([nt, ft]) if abs(nt - ft) > 1e-15 else None
        notes.append(
            "仅激励 P 线，N 线两端分别经驱动内阻和负载接地。峰值取整个观察窗内串扰的最大绝对值，包含后续反射。"
        )
    readings.update(
        {
            "差模 / 共模阻抗": eng(2 * zo, "Ω") + "  /  " + eng(0.5 * ze, "Ω"),
            "偶模 / 奇模阻抗": eng(ze, "Ω") + "  /  " + eng(zo, "Ω"),
            "偶模 / 奇模平行段延时": eng(m["even_delay_s"], "s") + "  /  " + eng(m["odd_delay_s"], "s"),
            "平行长度 / 区间": f"{m['coupled_length_mm']:.5g} mm  /  {len(records)} 段",
            "最长段边距": f"{m['gap_mm']:.5g} mm",
            "每线驱动 / 负载": eng(rs, "Ω") + "  /  " + eng(rl, "Ω"),
            "步长 / 起始残差": eng(m["sample_s"], "s") + "  /  " + eng(residual, "V"),
            "翻转前残差": mark(checks["settled"]) + "    上限 " + eng(0.001 * v["voltage"], "V"),
        }
    )
    check_abort(cancel)
    f = np.linspace(0, min(3 / v["edge"], 20 / delay), 513)
    if differential:
        a, b, c, d = _solve(0.5, -0.5, parts, 2 * np.pi * f, rs, rl, cancel)
        labels = ["V(DIFF) / VS", "Γd"]
        sweep = channel_data(f, c - d, 2 * (a - b) - 1)
        notes.append("频响按纯差模激励计算，去除了发射器自身的时间偏斜。")
    else:
        a, _, _, d = _solve(1.0, 0.0, parts, 2 * np.pi * f, rs, rl, cancel)
        labels = ["V(FEXT) / VS", "Γp"]
        sweep = channel_data(f, d, 2 * a - 1)
    return Capture(
        "time",
        t,
        values,
        {k: "A" if k.startswith("I") else "V" for k in values},
        info=dict(
            engine="Simulform · 耦合线",
            channel_response=sweep,
            channel_labels=labels,
            measurements=m,
            checks=checks,
            readings=readings,
            warnings=notes,
            visible=visible,
            focus=focus,
            coupled_sections=records,
        ),
        events=sorted(events, key=lambda q: q["time_s"]),
    )


def pair_model(diff):
    target = (
        {
            "skew": Field("N 发射偏斜", 60e-12, "s", -1e-6, 1e-6),
            "budget": Field("偏斜上限", 100e-12, "s", 0, 1e-6),
        }
        if diff
        else {"limit": Field("串扰上限", 0.1, "V", 0, 100)}
    )
    return Model(
        "高速信号",
        "差分对 · 偏斜" if diff else "耦合线 · 串扰",
        "对比 P、N 接收边沿，检查偏斜和共模变化。"
        if diff
        else "激励一根线，测量相邻静止线上近端和远端的串扰。可调线距或从板图选两条走线。",
        {
            "激励与判读": {
                "voltage": Field("开路源幅度", 1.0, "V", 0.01, 100),
                "edge": Field("全幅边沿", 100e-12, "s", 1e-13, 1e-6),
                **target,
            },
            "每线端接": {
                "termination": choice(
                    "端接方式",
                    "fixed",
                    {"fixed": "手填电阻", "geometric": "奇偶模几何均值", "odd": "奇模匹配"},
                ),
                "rs": Field("驱动内阻", 50.0, "Ω", 0.1, 10000, tip="仅在手填电阻时生效。"),
                "rl": Field("负载电阻", 50.0, "Ω", 0.1, 100000, tip="仅在手填电阻时生效。"),
            },
            "耦合截面": {
                "geometry": choice(
                    "截面类型", "microstrip", {"microstrip": "外层微带", "stripline": "内层带状线"}
                ),
                "length_mm": Field("平行线长", 60.0, "mm", 0.01, 5000),
                "width_mm": Field("每线宽度", 0.18, "mm", 0.001, 25),
                "gap_mm": Field("铜边间距", 0.15, "mm", 0.001, 25),
                "height_mm": Field("下方净距", 0.1, "mm", 0.005, 10),
                "upper_mm": Field(
                    "上方净距", 0.1, "mm", 0.005, 10, tip="内层走线的铜顶面到上方参考面的介质厚度。"
                ),
                "copper_um": Field("铜厚", 18.0, "µm", 0, 300),
                "er": Field("介电常数", 4.2, "", 1.0, 40.0),
                "resolution": integer(
                    "网格密度", 18, 8, 40, tip="逐步加密截面网格，核对奇偶模阻抗与串扰收敛。"
                ),
            },
        },
        partial(run_pair, differential=diff),
    )
