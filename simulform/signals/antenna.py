"""Antenna gallery. Port calculations and gain patterns share one operating point."""

from __future__ import annotations

import math
from functools import partial

import numpy as np
from scipy.constants import c

from ..board import DesignError
from .antenna_math import array_pattern, beamwidth, patch_pattern, patch_response, wire_impedance
from .capture import Capture
from .edges import mark
from .report import engineering as eng
from .schema import Field, Model, check_abort, choice, integer

DISPLAY = {"gain": "增益", "realized": "实现增益", "directivity": "指向性"}


def _db(value):
    return 10 * math.log10(max(float(value), 1e-20))


def _port(freq, z0, gamma):
    return dict(
        frequency_hz=freq.tolist(), s11_re=gamma.real.tolist(), s11_im=gamma.imag.tolist(), z0_ohm=z0
    )


def _matched_band(freq, gamma, best, target):
    """Contiguous band around the best match, interpolated in |S11|."""
    magnitude = np.abs(gamma)
    limit = 10 ** (-target / 20)
    if magnitude[best] > limit:
        return None

    def edge(step):
        i = best
        while 0 <= i + step < len(freq):
            j = i + step
            if magnitude[j] > limit:
                frac = (limit - magnitude[i]) / (magnitude[j] - magnitude[i])
                return float(freq[i] + frac * (freq[j] - freq[i])), False
            i = j
        return float(freq[i]), True

    lo, clipped_lo = edge(-1)
    hi, clipped_hi = edge(1)
    return dict(low_hz=lo, high_hz=hi, width_hz=hi - lo, clipped=clipped_lo or clipped_hi)


def _cut_peak(theta, values, target):
    """Strongest measured sample of the displayed cuts, preferring the steered lobe on ties."""
    levels = np.maximum.reduce(list(values.values()))
    tied = np.flatnonzero(np.isclose(levels, levels.max(), rtol=0, atol=1e-9))
    distance = np.abs((theta[tied] - target + 180) % 360 - 180)
    index = int(tied[np.argmin(distance)])
    channel = "/".join(k for k, v in values.items() if abs(v[index] - levels[index]) <= 1e-9)
    return index, channel, float(levels[index])


def _capture(v, engine, freq, gamma, index, e, h, d, efficiency, measures, notes, checks, rows):
    """Combine physical gain, polarization cuts, mismatch and complex impedance."""
    theta = np.linspace(0.0, 360.0, v["angles"] + 1)
    e, h = np.asarray(e, float), np.asarray(h, float)
    e[-1], h[-1] = e[0], h[0]
    s = complex(gamma[index])
    if not np.isfinite(s) or abs(s) >= 1:
        raise DesignError("观察频点的端口没有吸收净功率，请核对馈点、频段和残能衰减门限")
    if efficiency > 1.02:
        raise DesignError(
            f"观察频点的辐射功率达到输入净功率的 {100 * efficiency:.2f}%，能量不平衡。请增加介质网格层数、提高残能衰减门限。"
        )
    if not 0 < efficiency or not np.isfinite(d) or d <= 0:
        raise DesignError("观察频点没有有效的远场功率，建议检查馈点并加密网格")
    z = v["z0"] * (1 + s) / (1 - s)
    eta_m = 1 - abs(s) ** 2
    gain = d * efficiency
    realized = gain * eta_m
    power = {"gain": gain, "realized": realized, "directivity": d}[v["metric"]]
    peaks = _db(power)
    # The display has a finite dynamic range, not a finite physical null depth.
    cuts = {"E": e, "H": h}
    values = {key: peaks + 10 * np.log10(np.maximum(cut, 1e-12)) for key, cut in cuts.items()}
    cut_index, cut_channel, cut_value = _cut_peak(theta, values, measures.get("steering_deg", 0.0))
    best = int(np.argmin(abs(gamma)))
    band = _matched_band(freq, gamma, best, v["match_db"])
    interval = "扫描范围内没有达标点"
    if band:
        width = eng(band["width_hz"], "Hz", 4)
        interval = eng(band["low_hz"], "Hz", 6) + " – " + eng(band["high_hz"], "Hz", 6)
        interval += ("    ≥ " if band["clipped"] else "    ") + width
        notes.append(
            "匹配带宽只统计最低反射点所在的连续频段，边界按 |S11| 线性插值。触及扫描边界时仅给出已覆盖的带宽下限。"
        )
    widths = [beamwidth(cut) for cut in cuts.values()]
    checks["matching"] = bool(_db(abs(s) ** 2) <= -v["match_db"])
    checks["power"] = bool(efficiency <= 1 + 1e-8 and abs(gamma).max() <= 1 + 1e-8)
    if not checks["power"]:
        notes.append(
            "扫频出现 |S11| 大于 1 或远场功率超过输入净功率。保留原值，请检查残能门限、频带边缘和网格。"
        )
    if best in (0, len(freq) - 1):
        notes.append("最小反射位于扫频边缘，建议扩展扫描范围。")
    measures.update(
        frequency_hz=float(freq[index]),
        wavelength_m=float(c / freq[index]),
        cut_peak_deg=float(theta[cut_index]),
        cut_peak_dbi=cut_value,
        cut_peak_channel=cut_channel,
        directivity_dbi=_db(d),
        gain_dbi=_db(gain),
        realized_gain_dbi=_db(realized),
        radiation_efficiency=float(efficiency),
        mismatch_efficiency=eta_m,
        total_efficiency=float(efficiency * eta_m),
        input_r_ohm=z.real,
        input_x_ohm=z.imag,
        s11_db=_db(abs(s) ** 2),
        vswr=(1 + abs(s)) / (1 - abs(s)),
        min_s11_hz=float(freq[best]),
        min_s11_db=_db(abs(gamma[best]) ** 2),
        matched_band=band,
        e_width_deg=widths[0],
        h_width_deg=widths[1],
        max_gamma=float(np.max(abs(gamma))),
    )

    def width_label(val):
        return eng(val, "°", 4) if val is not None else "无独立半功率点"

    readings = {
        "方向图 · " + DISPLAY[v["metric"]]: eng(peaks, "dBi", 4) + "    " + eng(freq[index], "Hz", 6),
        "切面采样峰值": f"{cut_channel}  {eng(theta[cut_index], '°')}    {eng(cut_value, 'dBi')}",
        "指向性 / 增益": eng(_db(d), "dBi", 4) + "  /  " + eng(_db(gain), "dBi", 4),
        "实现增益": eng(_db(realized), "dBi", 4),
        "S11 · 观察频点": eng(measures["s11_db"], "dB", 4) + "    " + mark(checks["matching"]),
        "最低 S11": eng(measures["min_s11_db"], "dB", 4) + "    " + eng(freq[best], "Hz", 6),
        "匹配频段 / 带宽": interval,
        "输入阻抗 / 驻波比": f"{z.real:.4g} {z.imag:+.4g}j Ω   /   {measures['vswr']:.4g}",
        "辐射效率 / 总效率": f"{100 * efficiency:.3f}%  /  {100 * efficiency * eta_m:.3f}%",
        "半功率宽度 · E / H": width_label(widths[0]) + "  /  " + width_label(widths[1]),
        **rows,
        "端口参考 / 目标回波损耗": eng(v["z0"], "Ω") + f"   /   ≥ {v['match_db']:.4g} dB",
        "扫频功率检查": mark(checks["power"]) + f"    最大 |S11| {measures['max_gamma']:.5g}",
    }
    notes.extend(
        [
            "E 为 XZ 面，H 为 YZ 面。0° 指向 +Z，90° 分别指向 +X、+Y。零陷显示下限为峰值以下 120 dB。",
            "切面采样峰值取 E、H 两个切面的离散样点，受角度步长限制。全空间的最大辐射方向可能落在这两个切面之外。",
            "指向性按总辐射功率归一。增益计入天线损耗，实现增益再计入端口失配。S11 参考面为天线馈点，没有去嵌入馈线或接头。",
            "最低反射按离散频点查找，匹配检查只针对所选观察频率和给定回波损耗目标。",
        ]
    )
    return Capture(
        "angle",
        theta,
        values,
        {k: "dBi" for k in values},
        info=dict(
            engine=engine,
            measurements=measures,
            checks=checks,
            readings=readings,
            warnings=notes,
            polar=dict(
                channels=["E", "H"],
                floor_db=-40.0,
                peak_dbi=peaks,
                zero="+Z",
                metric=DISPLAY[v["metric"]],
                cut_peak_index=cut_index,
            ),
            port=_port(freq, v["z0"], gamma),
        ),
    )


def _validated(v, cancel):
    check_abort(cancel)
    p = dict(v)
    p["angles"] = int(p["angles"])
    return p


def wire(v, project, cancel, *, multiple):
    v = _validated(v, cancel)
    hz = v["hz"]
    wavelength = c / hz
    length = {"short": 0.05 * wavelength, "half": 0.5 * wavelength, "custom": v["length"] * 0.001}[
        v["element"]
    ]
    radius = v["radius"] * 0.001
    if not 0.001 <= length / wavelength <= 0.65 or length < 40 * radius:
        raise DesignError("振子总长需为 0.001 至 0.65 个波长，且至少为导线半径的 40 倍")
    freq = hz * np.linspace(1 - v["span"] * 0.01, 1 + v["span"] * 0.01, 401)
    if freq[-1] * length / c >= 0.9:
        raise DesignError("扫频上限处振子接近一整个波长，请减小振子长度或扫频范围")
    n = v.get("count", 1)
    spacing = v.get("spacing", 0.5)
    scan = v.get("scan", 0.0)
    taper = v.get("taper", "uniform")
    theta = np.linspace(0.0, 360.0, v["angles"] + 1)
    e, h, d = array_pattern(math.tau * length / wavelength, math.tau * spacing, n, scan, taper, theta)
    check_abort(cancel)
    z = wire_impedance(freq, length, radius) + v["loss"]
    index = len(freq) // 2
    efficiency = 1 - v["loss"] / z[index].real
    measures = dict(wire_length_m=length, radiation_r_ohm=float(z[index].real - v["loss"]), elements=n)
    rows = {"振子总长 / 辐射电阻": eng(length, "m") + "   /   " + eng(measures["radiation_r_ohm"], "Ω")}
    notes = [
        "自由空间、沿 X 轴的中心馈电细导线，正弦电流近似。按全空间功率积分求辐射电阻，感应电动势法估算电抗。串联损耗按给定电阻计算。"
    ]
    checks = {}
    if freq[-1] * length / c > 0.5:
        notes.append("半波以上的阻抗估算误差会增大，调整实际匹配网络前请用场求解或测量复核。")
    if multiple:
        checks["no_grating_lobes"] = bool(spacing * (1 + abs(math.sin(math.radians(scan)))) < 1)
        measures.update(
            spacing_m=spacing * wavelength,
            steering_deg=scan,
            phase_deg=-360 * spacing * math.sin(math.radians(scan)),
        )
        rows.update(
            {
                "目标扫描角 / 相邻相位": eng(scan, "°") + "  /  " + eng(measures["phase_deg"], "°"),
                "阵元中心距": eng(measures["spacing_m"], "m"),
                "无栅瓣检查": mark(checks["no_grating_lobes"]),
            }
        )
        notes.append(
            "阵元沿 Y 轴排列，相位使 H 面在目标角方向相干叠加。E 面固定为 XZ 切面。"
            "前后对称瓣等高时，标记最靠近目标扫描角的切面峰值。极坐标按 0° 到 360° 标示，−30° 等同于 330°。"
        )
        notes.append(
            "忽略互耦、馈电网络和幅相误差。端口曲线仅对应单个孤立阵元，未计算有源反射或整阵输入阻抗。"
        )
        if not checks["no_grating_lobes"]:
            notes.append("可见区内出现空间混叠，目标方向之外也有峰值。请减小阵元间距或扫描角。")
        if 360 / v["angles"] * n * spacing > 14:
            notes.append("当前角度步长相对波束较大，建议提高角度采样数。")
    gamma = (z - v["z0"]) / (z + v["z0"])
    return _capture(
        v,
        "Simulform · " + ("线阵叠加" if multiple else "细线振子"),
        freq,
        gamma,
        index,
        e,
        h,
        d,
        efficiency,
        measures,
        notes,
        checks,
        rows,
    )


def patch(v, project, cancel):
    v = _validated(v, cancel)
    details = None
    notes = [
        "基板上方为理想导体贴片，下方为理想地。沿 Z 方向从地到贴片施加一个集总端口，馈点位于 Y 中线。铜损、阻焊和同轴接头未建模。"
    ]
    if v["geometry"] != "manual":
        from .antenna_board import board_patch

        details = board_patch(v, project, notes, cancel)
        for k in ("length", "width", "board_x", "board_y", "feed", "height", "er"):
            v[k] = MODELS["patch"].fields[k].check(v[k])
    l, w, h = (v[key] * 0.001 for key in ("length", "width", "height"))
    if v["start"] >= v["stop"] or v["stop"] > 8 * v["start"]:
        raise DesignError("频率上限需高于下限，且不超过下限的 8 倍")
    if v["observe"] == "fixed" and not v["start"] <= v["hz"] <= v["stop"]:
        raise DesignError("指定观察频率必须位于扫频范围内")
    if v["board_x"] <= v["length"] or v["board_y"] <= v["width"]:
        raise DesignError("贴片在 X、Y 方向都需小于基板")
    if not 0.001 * v["length"] < abs(v["feed"]) < 0.5 * v["length"]:
        raise DesignError("馈点应位于贴片内部，避开中心零点和边缘")
    if h >= 0.2 * min(l, w) or max(l, w) * v["stop"] / c > 3:
        raise DesignError("贴片过厚或尺寸相对最高频率过大，请检查毫米和赫兹单位")
    f = np.linspace(v["start"], v["stop"], v["points"])
    rows = {
        "贴片 X × Y": f"{l * 1000:.6g} × {w * 1000:.6g} mm",
        "介质厚度 / 相对介电常数": f"{h * 1000:.6g} mm  /  {v['er']:.5g}",
        "馈点 X 偏移": f"{v['feed']:.6g} mm",
    }
    measures = dict(
        geometry_mm={k: v[k] for k in ("height", "length", "width", "board_x", "board_y", "feed")},
        er=v["er"],
    )
    checks = {}
    if v["solver"] == "openems":
        from .openems import simulate

        q = simulate(v, cancel)
        engine = q["engine"]
        gamma = np.asarray(q["s11_re"]) + 1j * np.asarray(q["s11_im"])
        i = q["index"]
        e, hh, d, eta = q["e"], q["h"], q["peak_directivity"], q["efficiency"]
        field = measures["field"] = q["field"]
        if field["excitation_hz"][1] > v["stop"] * 1.000001:
            f0, f1 = field["excitation_hz"]
            notes.append(
                f"窄带扫频采用 {eng(f0, 'Hz')} 到 {eng(f1, 'Hz')} 的较宽脉冲激励，按激励上限划分网格，端口仍只输出指定频段。"
            )
        rows.update(
            {
                "网格 / 边界": " × ".join(map(str, field["grid"])) + "   " + v["boundary"],
                "时间步长 / 步数": eng(field["timestep_s"], "s") + "  /  " + str(field["steps"]),
            }
        )
        notes.extend(
            [
                "openEMS 三维时域场求解，有限矩形基板和地。六面使用同一吸收边界，近远场变换得到两个主截面的辐射方向图。",
                f"高斯脉冲覆盖给定频段。按 {eng(v['ref_freq'], 'Hz')} 的损耗正切换算为固定电导率 {field['kappa_s_m']:.5g} S/m。目标残能 −{v['decay']} dB。",
                "单次场解不能证明网格已收敛。请分别减小单元尺寸、增加介质分层，比较最低反射频率、端口阻抗和指向性。",
            ]
        )
    else:
        engine = "Simulform · TM10 双缝"
        z, eff, di, fr = patch_response(
            f, l, w, h, v["feed"] * 0.001, v["er"], v["tan_delta"], v["ref_freq"]
        )
        gamma = (z - v["z0"]) / (z + v["z0"])
        i = int(np.argmin(abs(gamma)) if v["observe"] == "best" else np.argmin(abs(f - v["hz"])))
        e, hh = patch_pattern(f[i], l, w, np.linspace(0.0, 360.0, v["angles"] + 1))
        d, eta = di[i], eff[i]
        rows["TM10 估计谐振频率"] = eng(fr, "Hz", 6)
        measures["tm10_hz"] = fr
        checks["near_mode"] = bool(abs(f[i] / fr - 1) <= 0.15 and h / min(l, w) < 0.1)
        notes.extend(
            [
                "估算采用单模双缝辐射、边缘场长度修正和等效并联谐振器。地和介质按无限大处理，忽略背瓣和馈针电感。基板外形和场网格只影响 openEMS。",
                "端口曲线只在 TM10 附近有参考意义，未计算其他谐振模式。厚基板和明显偏离谐振点时请选三维场求解。",
            ]
        )
        rows["单模近似适用性"] = mark(checks["near_mode"])
    if details:
        rows["贴片焊盘 / 参考地"] = details["pad"] + "  /  " + details["reference"]
    check_abort(cancel)
    result = _capture(v, engine, f, gamma, i, e, hh, d, eta, measures, notes, checks, rows)
    if details:
        result.info["board"] = details
    return result


COMMON = {
    "z0": Field("参考阻抗", 50.0, "Ω", 1.0, 1000.0),
    "match_db": Field("回波损耗目标", 10.0, "dB", 0.01, 100.0),
    "metric": choice("显示量", "gain", DISPLAY),
    "angles": choice("角度步长", "360", {"180": "2°", "360": "1°", "720": "0.5°", "1440": "0.25°"}),
}
WIRE = {
    "hz": Field("工作频率", 1e9, "Hz", 1e5, 300e9),
    "element": choice(
        "振子总长", "half", {"half": "半波振子", "short": "短振子 · 0.05 λ", "custom": "指定长度"}
    ),
    "length": Field("指定长度", 150.0, "mm", 0.01, 1e6, tip="仅在振子总长选指定长度时使用"),
    "radius": Field("导线半径", 0.10, "mm", 0.00001, 100.0),
    "loss": Field("串联损耗", 0.0, "Ω", 0.0, 1e5),
    "span": Field("扫频 ±", 20.0, "%", 0.01, 90.0),
}
ARRAY = {
    "count": integer("阵元数量", 8, 2, 32),
    "spacing": Field("中心间距", 0.5, "λ", 0.05, 1.5),
    "scan": Field("扫描角", 20.0, "°", -85.0, 85.0),
    "taper": choice("激励幅度", "uniform", {"uniform": "等幅", "hamming": "汉明窗"}),
}
PATCH = {
    "solver": choice("求解器", "analytic", {"analytic": "内置双缝估算", "openems": "openEMS 三维场"}),
    "geometry": choice(
        "几何来源",
        "manual",
        {"manual": "手动矩形", "board": "PCB 铜面和层叠", "board_user": "PCB 铜面＋手填介质"},
    ),
    "pad": Field("顶层馈点", "", tip="留空时自动查找唯一顶层贴片焊盘，或填写编号如 J1.1"),
    "reference": Field("底层参考地", "GND"),
    "length": Field("贴片 X 长", 32.0, "mm", 0.05, 5000),
    "width": Field("贴片 Y 宽", 40.0, "mm", 0.05, 5000),
    "feed": Field("馈点 X 偏移", -6.0, "mm", -2500.0, 2500.0, tip="相对贴片中心，在 Y 中线上"),
    "board_x": Field("基板 X", 60.0, "mm", 0.1, 10000),
    "board_y": Field("基板 Y", 60.0, "mm", 0.1, 10000),
}
SUBSTRATE = {
    "height": Field("介质厚度", 1.524, "mm", 0.001, 100),
    "er": Field("相对介电常数", 3.38, "", 1.0, 30.0),
    "tan_delta": Field("损耗正切", 0.001, "", 0.0, 0.2),
    "ref_freq": Field("损耗参考频率", 2.45e9, "Hz", 1e5, 300e9),
}
BAND = {
    "start": Field("下限", 1e9, "Hz", 1e6, 300e9),
    "stop": Field("上限", 3e9, "Hz", 1e6, 300e9),
    "points": integer("扫频点数", 401, 21, 2001),
    "observe": choice("观察频点", "best", {"best": "最低反射", "fixed": "指定频率附近"}),
    "hz": Field("指定频率", 2.45e9, "Hz", 1e6, 300e9, tip="使用最接近的扫频采样点"),
}
FIELD = {
    "mesh": integer("每波长单元数", 20, 16, 60, tip="以扫频上限的自由空间波长计算"),
    "layers": integer("介质网格层数", 4, 2, 12),
    "boundary": choice("六面边界", "MUR", {"MUR": "Mur", "PML_8": "PML · 8 层"}),
    "decay": integer("残能衰减", 60, 40, 65, "dB"),
}

MODELS = {
    "dipole": Model(
        "射频",
        "振子天线 · 短振子与半波",
        "选择振子长度，比较指向性、输入阻抗和端口失配对实现增益的影响。",
        {"自由空间振子": WIRE, "端口和方向图": COMMON},
        partial(wire, multiple=False),
    ),
    "array": Model(
        "射频",
        "线阵 · 扫描与栅瓣",
        "沿 Y 轴排列振子。改变间距和相位，检查主瓣方向、波束宽度及栅瓣。",
        {"线阵": ARRAY, "单个振子": WIRE, "端口和方向图": COMMON},
        partial(wire, multiple=True),
    ),
    "patch": Model(
        "射频",
        "矩形贴片 · 方向图与端口",
        "手动指定尺寸或提取双层板铜面。估算贴片匹配和辐射，或用独立 openEMS 做三维场复核。",
        {
            "贴片和馈点": PATCH,
            "基板材料": SUBSTRATE,
            "频率": BAND,
            "端口和方向图": COMMON,
            "仅 openEMS": FIELD,
        },
        patch,
    ),
}
