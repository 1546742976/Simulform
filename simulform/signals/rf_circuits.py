"""Power-wave two-ports and lumped L-section matching for real reference loads."""

from __future__ import annotations

import numpy as np

from ..board import DesignError
from .edges import mark
from .report import engineering as eng
from .rf_view import network_capture
from .schema import check_abort
from .touchstone import Network, read_network


def sweep(v):
    a, b = v["start"], v["stop"]
    if not 0 < a < b:
        raise DesignError("扫频范围需要满足 0 < 起始频率 < 终止频率")
    return (np.geomspace if v["axis"] == "log" else np.linspace)(a, b, v["count"])


def symmetric(reflect, transmit):
    m = np.empty(np.shape(reflect) + (2, 2), dtype=complex)
    m[..., 0, 0] = m[..., 1, 1] = reflect
    m[..., 1, 0] = m[..., 0, 1] = transmit
    return m


def series(z, ref):
    """Series impedance between ports with equal real reference impedance."""
    return symmetric(z / (z + 2 * ref), 2 * ref / (z + 2 * ref))


def shunt(y, ref):
    return symmetric(-y * ref / (2 + y * ref), 2 / (2 + y * ref))


def combine(a, b):
    """Cascade via the internal reflection series. Avoid growing ABCD exponentials."""
    denominator = 1 - a[..., 1, 1] * b[..., 0, 0]
    if np.any(np.abs(denominator) < 1e-14):
        raise DesignError("级联网络在采样频率处奇异，请检查短路、开路和无损谐振")
    out = np.empty(np.broadcast_shapes(a.shape, b.shape), dtype=complex)
    out[..., 0, 0] = a[..., 0, 0] + a[..., 0, 1] * b[..., 0, 0] * a[..., 1, 0] / denominator
    out[..., 1, 1] = b[..., 1, 1] + b[..., 1, 0] * a[..., 1, 1] * b[..., 0, 1] / denominator
    out[..., 1, 0] = a[..., 1, 0] * b[..., 1, 0] / denominator
    out[..., 0, 1] = a[..., 0, 1] * b[..., 0, 1] / denominator
    return out


def butterworth(freq, cutoff, z0):
    """Third-order doubly terminated low-pass prototype g = (1,2,1)."""
    u = 1j * freq / cutoff
    side = series(u * z0, z0)
    return Network(freq, combine(combine(side, shunt(2 * u / z0, z0)), side), z0)


def synthesize(z_load, z0, positive):
    """Match one passive load. Output the series reactance and shunt susceptance.

    At a low resistance, fix series reactance to set conductance to 1/Z0,
    then cancel its susceptance at the generator. At a high resistance solve
    the dual problem, starting with shunt susceptance at the load.
    """
    if not np.isfinite(z_load) or z_load.real < 1e-8:
        raise DesignError("自动匹配要求目标频点的负载电阻为正，不能为理想开路或纯电抗")
    sign = 1 if positive else -1
    r = z_load.real
    if r <= z0:
        x = sign * np.sqrt(r * (z0 - r))
        return "input", x - z_load.imag, x / (r * z0)
    y = 1 / z_load
    g = y.real
    b = sign * np.sqrt(max(0.0, g * (1 / z0 - g)))
    return "load", b * z0 / g, b - y.imag


def _at_frequency(n, w0):
    """L, C selected from a series reactance at omega0. Zero is a wire."""
    if abs(n) < 1e-13:
        return "wire", 0.0
    return ("L", float(n / w0)) if n > 0 else ("C", float(-1 / (w0 * n)))


def _branch(kind, size, w, w0, q):
    """Finite component Q represented by constant series ESR at the target."""
    if kind == "wire":
        return np.zeros(len(w), dtype=complex)
    if size <= 0:
        raise DesignError("使用的电感和电容需要正数值")
    x = w * size if kind == "L" else -1 / (w * size)
    x0 = w0 * size if kind == "L" else -1 / (w0 * size)
    return (abs(x0) / q if q else 0.0) + 1j * x


def _part(component):
    kind, size = component
    if kind == "L":
        return "电感 " + eng(size, "H", 7)
    if kind == "C":
        return "电容 " + eng(size, "F", 7)
    return "无元件"


def _load(v, cancel):
    z0 = v["zref"]
    if v.get("_network") is not None:
        file = read_network(v["_network"], cancel)
        if file.nports != 1 or file.order:
            raise DesignError("L 匹配的导入负载应为单端口 .s1p 反射数据")
        if file.placeholder:
            raise DesignError("没有有效的实数端口参考，不能将反射系数转换成实测负载")
        if transmission_only(file):
            raise DesignError("该文件名标明只有传输数据。匹配需要实际负载的反射系数。")
        n = file.renormalized(z0)
        mask = n.frequency > 0
        f = n.frequency[mask]
        if not len(f):
            raise DesignError("负载需要正频率数据")
        return f, n.s[mask, 0, 0], n
    f = sweep(v)
    w = 2 * np.pi * f
    z = v["r_load"] + 1j * w * v["l_load"]
    if v["c_load"] > 0:
        z += 1 / (1j * w * v["c_load"])
    return f, (z - z0) / (z + z0), None


def transmission_only(net):
    import re

    return net.nports == 1 and bool(
        re.fullmatch(r"s[12][12]\.(s1p|ts)", net.name, re.IGNORECASE) and net.name[1] != net.name[2]
    )


def run_match(v, project, cancel):
    check_abort(cancel)
    z0 = v["zref"]
    f, gamma, src = _load(v, cancel)
    if not f[0] <= v["monitor"] <= f[-1]:
        raise DesignError(f"匹配频率需要在负载频带 {eng(f[0], 'Hz')} 到 {eng(f[-1], 'Hz')} 内")
    if np.any(np.abs(gamma) > 1.000001):
        raise DesignError("负载有反射幅值大于 1 的频点。请核对无源性，或在文件分析中查看原始数据。")
    i = int(np.argmin(np.abs(f - v["monitor"])))
    w = 2 * np.pi * f
    w0 = w[i]
    if v["method"] == "manual":
        location = v["location"]

        def choice_part(prefix):
            k = v[prefix + "_kind"]
            return k, v[prefix + "_" + k.lower()] if k in ("L", "C") else 0.0

        se = choice_part("se")
        pa = choice_part("pa")
    else:
        if abs(1 - gamma[i]) < 1e-13:
            raise DesignError("请避开理想开路频点")
        z = z0 * (1 + gamma[i]) / (1 - gamma[i])
        location, x, b = synthesize(z, z0, v["method"] == "positive")
        se = _at_frequency(x, w0)
        pa = ("open", 0.0) if abs(b) < 1e-15 else _at_frequency(-1 / b, w0)
    a = series(_branch(*se, w, w0, v["quality"]), z0)
    y = np.zeros_like(gamma) if pa[0] == "open" else 1 / _branch(*pa, w, w0, v["quality"])
    b = shunt(y, z0)
    net = combine(b, a) if location == "input" else combine(a, b)
    denom = 1 - net[:, 1, 1] * gamma
    if np.any(np.abs(denom) < 1e-13):
        raise DesignError("网络和负载构成奇异谐振，请核对负载与器件数值")
    matched = net[:, 0, 0] + net[:, 0, 1] * net[:, 1, 0] * gamma / denom
    gain = np.abs(net[:, 1, 0] / denom) ** 2 * np.maximum(0, 1 - np.abs(gamma) ** 2)
    result = Network(f, matched[:, None, None], z0)
    c = network_capture(result, engine="Simulform · L 型匹配", monitor=v["monitor"], cancel=cancel)
    c.values["原负载 Γ"] = gamma
    c.units["原负载 Γ"] = ""
    c.info["visible"] = ["S11 幅值", "原负载 Γ 幅值"]
    m = c.info["measurements"]
    r = c.info["readings"]
    watts = v["power"] * 1e-3
    m.update(
        shunt_at=location,
        series_kind=se[0],
        shunt_kind=pa[0],
        series_si=se[1],
        shunt_si=pa[1],
        original_gamma_abs=float(abs(gamma[i])),
        load_power_w=float(gain[i] * watts),
        network_loss_w=float(max(0, 1 - abs(matched[i]) ** 2 - gain[i]) * watts) if v["quality"] else 0.0,
        reflected_power_w=float(abs(matched[i]) ** 2 * watts),
    )
    good = bool(abs(matched[i]) <= 10 ** (-v["return_target"] / 20.0))
    c.info["checks"]["matching"] = good
    c.info["readings"] = {
        "匹配频点": r.pop("分析频点"),
        "目标回波损耗": mark(good) + "   ≥ " + eng(v["return_target"], "dB"),
        "串联元件": _part(se),
        "并联元件": _part(pa) + " · " + ("信号源侧" if location == "input" else "负载侧"),
        "反射幅值 · 原始 → 匹配": f"{abs(gamma[i]):.6g}  →  "
        + ("< 10⁻¹²" if abs(matched[i]) < 1e-12 else f"{abs(matched[i]):.6g}"),
        "负载获得功率": eng(m["load_power_w"], "W"),
        "匹配网络损耗": eng(m["network_loss_w"], "W"),
        "反射功率": eng(m["reflected_power_w"], "W"),
        **r,
    }
    c.info["warnings"] += [
        "图中 S11 是匹配网络接上负载后，从信号源一侧看到的反射。导出为单端口，不包含原负载曲线。",
        "自动匹配按理想器件计算两种解。Q 为 0 时按无损元件，否则使用目标频点的等效串联电阻。未计封装寄生和自谐振。",
        "功率按源内阻与参考阻抗一致时的可用功率计算，负载功率和元件损耗在匹配频点读取。",
    ]
    if src is not None:
        c.info["file"] = {"name": src.name, "sha256": src.sha256}
        c.info["readings"]["导入负载文件"] = src.name + " · " + src.sha256[:12]
        c.info["warnings"] += list(src.notes) + [
            "使用导入的一端口正频率数据，外部 RLC 和扫频设置不参与计算。"
        ]
    return c
