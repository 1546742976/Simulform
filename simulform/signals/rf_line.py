"""Piecewise lossy two-port model of PCB transmission lines.

All exported quantities are SI. Geometry keys use the mm / µm units of
signals.route. Each longitudinal section is cascaded exactly once.
"""

from __future__ import annotations

import math
from dataclasses import dataclass

import numpy as np

from ..board import DesignError
from .field import C0, ETA0, microstrip, section
from .report import engineering as eng
from .rf_circuits import combine, series, shunt, sweep, symmetric
from .rf_view import network_capture
from .schema import check_abort
from .touchstone import Network

MU0 = 4e-7 * np.pi


@dataclass(frozen=True)
class Strip:
    width: float
    height: float
    copper: float
    er: float
    effective: float
    impedance: float
    rho: float
    micro: bool = True
    layer: int = 1


def manual_strip(v, width=None):
    w = width or v["width_mm"]
    h = v["h_mm"]
    t = v["copper_um"] * 0.001
    er = v["er"]
    micro = v["kind"] in ("microstrip", "field")
    if v["kind"] == "field":
        mode = section(w, h, t, er, resolution=32).odd
        z0, ee = mode.impedance, mode.er_eff
    elif micro:
        mode = microstrip(w, h, t, er)
        z0, ee = mode.impedance, mode.er_eff
    elif v["kind"] == "stripline":
        mode = section(w, h, t, er, upper=v["top_mm"], resolution=26).odd
        z0, ee = mode.impedance, mode.er_eff
    else:
        z0, ee = v["impedance"], er
    return Strip(w * 1e-3, h * 1e-3, t * 1e-3, er, ee, z0, v["rho"] * 1e-9, micro)


def _from_section(s, layer_count):
    w = s["width_mm"] * 1e-3
    t = s["thickness_mm"] * 1e-3
    rho = s["r_ohm"] * w * t / (s["length_mm"] * 1e-3)
    return Strip(
        w,
        s["gap_mm"] * 1e-3,
        t,
        s["er"],
        s["er_eff"],
        s["z0"],
        rho,
        s["method"] == "HJ" or s["layer"] in (1, layer_count),
        s["layer"],
    )


def _material(f, er, v):
    """Log-distributed dielectric relaxation, anchored at the given test frequency."""
    tand = v["tand"] if v["loss"] in ("both", "dielectric") else 0.0
    if v["disp"] != "wide" or tand == 0:
        return np.full_like(f, er, dtype=float), np.full_like(f, tand, dtype=float)
    lo, hi = 1e3, 1e12

    def shape(x):
        return np.log((hi + 1j * x) / (lo + 1j * x))

    mid = shape(v["f_ref"])
    value = er + er * tand / (-mid.imag) * (shape(f) - mid.real)
    if np.any(value.real < 1.0):
        raise DesignError("宽带介质模型给出小于 1 的介电常数，请检查损耗或材料参考频率")
    return value.real, -value.imag / value.real


def _kj(f_hz, strip, er, ee, z):
    """Kirschning–Jansen microstrip dispersion, fn in GHz·mm.

    Mathematical model and validity ranges in Qucs technical papers,
    single microstrip line, equations (11.26)–(11.50).
    """
    u = strip.width / strip.height
    x = f_hz * strip.height * 1e-6
    p1 = 0.27488 + u * (0.6315 + 0.525 / (1 + 0.0157 * x) ** 20) - 0.065683 * np.exp(-8.7513 * u)
    p2 = -0.33622 * np.expm1(-0.03442 * er)
    p3 = -0.0363 * np.exp(-4.6 * u) * np.expm1(-((x / 38.7) ** 4.97))
    p4 = 1 - 2.751 * np.expm1(-((er / 15.916) ** 8))
    y = er - (er - ee) / (1 + p1 * p2 * (x * (0.1844 + p3 * p4)) ** 1.5763)

    # Evaluate the impedance ratio in terms of the static and dispersive
    # effective permittivities, preserving the 0-frequency limit.
    r7 = 1.206 + 0.3144 * np.exp(-np.minimum(20, 0.03891 * er**1.4)) * np.expm1(-min(20, 0.267 * u**7))
    exponent = 0.004625 * 4.766 * np.exp(-3.228 * u**0.641) * er**1.674 * (x / 18.365) ** 2.745
    r8 = 1 - 1.275 * np.expm1(-exponent)
    ec = (er - 1) ** 6
    r4 = 0.016 + (0.0514 * er) ** 4.524
    r5 = (x / 28.843) ** 12
    r9 = (
        (5.086 * r4 / (0.3838 + 0.386 * r4))
        * (r5 / (1 + 1.2992 * r5))
        * np.exp(-min(20, 22.20 * u**1.92))
        * ec
        / (1 + 10 * ec)
    )
    r11 = (x / 19.47) ** 6
    r16 = 1 - 0.0503 * er**2 * (r11 / (1 + 0.0962 * r11)) * np.expm1(-((u / 15) ** 6))
    r15 = 0.707 * (0.00044 * er**2.136 + 0.0184) * (x / 12.3) ** 1.097
    r17 = r7 * (1 - 1.1241 * np.exp(-0.026 * x**1.15656 - r15) / ((1 + 0.00245 * u**2) * r16))
    ratio = (0.9408 * y**r8 - 0.9603) / ((0.9408 - r9) * ee**r8 - 0.9603)
    if np.any(ratio <= 0) or not np.all(np.isfinite(ratio)):
        raise DesignError("当前截面超出色散公式适用区间，请减小频率或改用固定介电常数")
    return y, z * ratio**r17


def propagation(strip, f, v, notes):
    """Convert the cross-section to frequency dependent RLGC and passive roots."""
    er, tand = _material(f, strip.er, v)
    # Constant filling factor is a quasi-static approximation for variable Dk.
    fill = (strip.effective - 1) / (strip.er - 1) if strip.er > 1 else 1.0
    fill = float(np.clip(fill, 0, 1))
    ee = 1 + fill * (er - 1)
    z = strip.impedance * np.sqrt(strip.effective / ee)
    if v["disp"] != "off" and strip.micro:
        # Adding high frequencies must not switch off dispersion at lower
        # frequencies. Hold the geometry term at its upper frequency limit
        # to avoid an abrupt phase jump and a fictitious group-delay spike.
        valid = (0.1 <= strip.width / strip.height <= 10) & (er >= 1.1) & (er <= 18)
        if valid.any():
            ceiling = 0.1 * C0 / strip.height
            band = np.minimum(f[valid], ceiling)
            ee[valid], z[valid] = _kj(band, strip, er[valid], ee[valid], z[valid])
            if f[valid][-1] > ceiling:
                notes.add(
                    "部分微带超过几何色散频率上限（介质厚度为自由空间波长的 1/10）。"
                    "超过上限的频点按上限频率估计几何项，材料与传播仍用实际频率。"
                )
        if not valid.all():
            notes.add("部分微带的宽高比或介电常数超出几何色散范围。对应频点采用准静态截面与所选材料模型。")
    w = 2 * np.pi * f
    beta = w * np.sqrt(ee) / C0
    loss_factor = tand * er / ee * np.divide(ee - 1, er - 1, out=np.ones_like(er), where=er != 1)
    y = beta / z * (loss_factor + 1j)
    zs = 1j * beta * z
    if v["loss"] in ("both", "copper"):
        # Surface resistance, H–J current distribution and roughness factors.
        skin = np.sqrt(strip.rho / (np.pi * MU0 * f))
        ki = np.exp(-1.2 * (z / ETA0) ** 0.7)
        kr = 1 + (2 / np.pi) * np.arctan(1.4 * (v["rough_um"] * 1e-6 / skin) ** 2)
        ac = 2 * strip.rho * ki * kr / (skin * strip.width)
        dc = strip.rho / (strip.width * strip.copper)
        if strip.copper < 3 * skin[0]:
            notes.add("部分频点铜厚小于三倍趋肤深度。低频电阻由直流和表面损耗平滑近似。")
        if not strip.micro:
            notes.add("带状线、内层或指定阻抗的导体损耗按等宽导体近似。")
        zs = zs + np.hypot(ac, dc)
    return np.sqrt(zs / y), np.sqrt(zs * y)


def line_scattering(z, gamma, length, reference):
    """Symmetric transmission line at two equal reference impedances."""
    prop = np.exp(-gamma * length)
    r = (z - reference) / (z + reference)
    den = 1 - (r * prop) ** 2
    if np.any(np.abs(den) < 1e-14):
        raise DesignError("传输线阻抗比或频率超出数值范围")
    return symmetric(r * (1 - prop**2) / den, (1 - r * r) * prop / den)


def step_scattering(left, right, f, zref, notes):
    """Compact strip-width step (Qucs technical papers 11.202–11.206)."""
    if left.width == right.width:
        return None
    if not (
        left.micro
        and right.micro
        and left.layer == right.layer
        and math.isclose(left.er, right.er)
        and math.isclose(left.height, right.height)
    ):
        notes.add("台阶近似仅适用于同层、同材料、同高度的相邻微带。其余过渡只计特性阻抗变化。")
        return None
    ratio = max(left.width, right.width) / min(left.width, right.width)
    if not 1.5 <= ratio <= 3.5 or left.er > 10:
        notes.add("部分宽度比或介电常数超出台阶模型适用范围，此处只计阻抗不连续。")
        return None
    if not 0.95 <= min(left.width, right.width) / left.height <= 1.05:
        notes.add("台阶电感原式的标定点为窄线宽度等于介质厚度。本例偏离该条件，按近似值使用。")
    log_er = math.log10(left.er)
    c = (
        1e-12
        * math.sqrt(left.width * right.width)
        * ((10.1 * log_er + 2.33) * ratio - 12.6 * log_er - 3.17)
    )
    total = 1e-9 * left.height * (40.5 * (ratio - 1) - 75 * math.log10(ratio) + 0.2 * (ratio - 1) ** 2)
    l1, l2 = (s.impedance * math.sqrt(s.effective) for s in (left, right))
    before = total * l1 / (l1 + l2)
    jw = 2j * np.pi * f
    return combine(
        combine(series(jw * before, zref), shunt(jw * c, zref)), series(jw * (total - before), zref)
    )


def _parts(v, project):
    path = v.get("_routes", {}).get("LINE")
    if not path:
        main = manual_strip(v)
        if v["launch_mm"]:
            if not main.micro or v["launch_mm"] < v["width_mm"]:
                raise DesignError("两端宽线仅用于微带台阶，宽度应不小于中间走线。无需台阶时填 0。")
            outer = manual_strip(v, v["launch_mm"])
            return [(outer, 0), (main, v["length_mm"] * 0.001), (outer, 0)]
        return [(main, v["length_mm"] * 0.001)]
    parts = []
    last_via = None
    for s in path["sections"]:
        if s["kind"] == "via":
            # Several adjacent-layer spans through one barrel are one via.
            if last_via == s["ident"]:
                parts[-1] = (None, parts[-1][1] + s["r_ohm"])
            else:
                parts.append((None, s["r_ohm"]))
            last_via = s["ident"]
        else:
            last_via = None
            strip = _from_section(s, len(project.board.layers) if project else None)
            length = s["length_mm"] * 0.001
            if parts and parts[-1][0] == strip:
                parts[-1] = (strip, parts[-1][1] + length)
            else:
                parts.append((strip, length))
    return parts


def run_line(v, project, cancel):
    check_abort(cancel)
    f = sweep(v)
    parts = _parts(v, project)
    if len(parts) * len(f) > 4_000_000:
        raise DesignError("走线分段与频点数的乘积超过 400 万，请减少扫频点或选择更短的路径")
    ref = v["zref"]
    notes = set()
    route = v.get("_routes", {}).get("LINE")
    trl = v["reference"] == "trl"
    if trl:
        if route or not v["launch_mm"] or not parts[0][0].micro:
            raise DesignError("宽线 TRL 参考需要手动微带，且两端宽线的宽度大于零。")
        ref, _ = propagation(parts[0][0], f, v, notes)
        notes.add(
            "端口按两端宽线的复特性阻抗计算行波比，固定实数参考未用。只导出频率和复数 CSV，不按 50 Ω 输出 S 文件。"
        )
    if route:
        notes.add(
            "使用 PCB 工况中的温度、层叠、铜厚、走线和过孔。手动几何和电阻率已忽略。射频损耗、材料色散和过孔寄生参数来自本次实验。"
        )
        if route["via_count"]:
            notes.add(
                "每个过孔只计所选直流铜损和用户给出的串联电感、两端均分的并联电容。未自动求解过孔残桩、平面开窗与回流过孔。"
            )
        if any(s.get("method") == "2D" for s in route["sections"]):
            notes.add("二维提取段使用静电截面及所选材料色散，几何色散和宽度台阶只用于外层微带。")
    first = None
    prev = None
    step_count = 0
    distance = 0.0
    flight = 0.0
    loss = 0.0
    result = symmetric(np.zeros(len(f)), np.ones(len(f)))
    idx = int(np.argmin(abs(f - v["monitor"]))) if v["monitor"] else len(f) // 2
    for strip, length in parts:
        check_abort(cancel)
        if strip is None:
            resistance = length if v["loss"] in ("copper", "both") else 0.0
            via = series(resistance + 2j * np.pi * f * v["via_l"], ref)
            pad = shunt(1j * np.pi * f * v["via_c"], ref)
            result = combine(result, combine(combine(pad, via), pad))
        else:
            if prev is not None and v["steps"] == "auto":
                step = step_scattering(prev, strip, f, ref, notes)
                if step is not None:
                    result = combine(result, step)
                    step_count += 1
            if length > 0:
                z, gamma = propagation(strip, f, v, notes)
                if first is None:
                    first = z[idx]
                result = combine(result, line_scattering(z, gamma, length, ref))
                distance += length
                flight += gamma[idx].imag * length / (2 * np.pi * f[idx])
                loss += 8.685889638 * gamma[idx].real * length
        prev = strip
    if first is None:
        raise DesignError("找不到非零长度的走线")
    if not route and not trl and v["launch_mm"] and not step_count:
        notes.add(
            "固定实数参考面在宽窄交接处。两端宽线长度为零，当前未计入台阶寄生，宽线宽度不影响结果。"
            "如需按宽线阻抗作为参考，请选择宽线 TRL。"
        )
    check_abort(cancel)
    n = Network(f, result, v["zref"], placeholder=trl)
    nominal = sum(length * math.sqrt(strip.effective) / C0 for strip, length in parts if strip)
    c = network_capture(
        n, engine="Simulform · 分布参数", monitor=v["monitor"], q=1, cancel=cancel, flight=nominal
    )
    if trl:
        c.info.pop("touchstone")
        c.info["measurements"].update(
            trl_reference_r_ohm=float(ref[idx].real), trl_reference_x_ohm=float(ref[idx].imag)
        )
        c.info["readings"]["端口参考阻抗"] = f"宽线 {ref[idx].real:.5g} {ref[idx].imag:+.4g}j Ω"
    c.info["measurements"].update(
        line_length_m=float(distance),
        first_zc_real_ohm=float(first.real),
        first_zc_imag_ohm=float(first.imag),
        line_phase_delay_s=float(flight),
        propagation_loss_db=float(loss),
        steps=step_count,
    )
    c.info["readings"].update(
        {
            "首段特性阻抗": f"{first.real:.5g} {first.imag:+.4g}j Ω",
            "平面线长 / 宽度台阶": eng(distance, "m") + f" / {step_count} 个",
            "传播损耗 · 不含反射": eng(loss, "dB"),
            "走线相位延迟": eng(flight, "s"),
        }
    )
    c.info["warnings"] += sorted(notes) + [
        "端口参考面在走线两端，按每段 RLGC 和过渡电路级联。相位延迟与传播损耗只含平面走线。未求解辐射、高阶模和连接器。",
        "有效介电常数使用准静态填充比例。开启宽带材料时以指定参考频率为锚点，用 1 kHz 至 1 THz 的对数弛豫近似。",
    ]
    return c
