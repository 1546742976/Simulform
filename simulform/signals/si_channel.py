"""Loaded linear transmission channels. Voltage is relative to the load bias.

Each transfer function multiplies a Thevenin open-circuit voltage. Distances
inside this module are in metres. The PCB route extractor uses mm.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field

import numpy as np

from ..board import DesignError
from .field import C0
from .schema import check_abort


@dataclass(frozen=True)
class Line:
    z: float
    delay: float
    length: float
    resistance: float = 0.0


@dataclass
class Response:
    near: np.ndarray
    far: np.ndarray
    delay: float
    impedance: float
    mode: str
    notes: list[str]
    common: np.ndarray | None = None
    placeholder: bool = False
    details: dict = field(default_factory=dict)

    @property
    def reflection(self):
        # Source reference = driver impedance, so Vnear / Vinc = 1 + Gamma.
        return self.near * 2 - 1


def channel_data(frequency, gain, reflection):
    """Compact complex response used by the log plots and CSV export."""
    return {
        "frequency_hz": frequency.tolist(),
        "gain_real": gain.real.tolist(),
        "gain_imag": gain.imag.tolist(),
        "reflection_real": reflection.real.tolist(),
        "reflection_imag": reflection.imag.tolist(),
    }


def _uniform(previous, z, delay, length, resistance):
    if not math.isclose(previous.z, z, rel_tol=1e-10):
        return False
    if not length or not previous.length:
        return length == previous.length
    return math.isclose(delay * previous.length, previous.delay * length, rel_tol=1e-10) and math.isclose(
        resistance * previous.length, previous.resistance * length, rel_tol=1e-10
    )


def from_route(path):
    """Collapse subdivisions only within one uniform piece of copper."""
    pieces = []
    for s in path["sections"]:
        length = s["length_mm"] * 1e-3 if s["kind"] == "trace" else 0.0
        z = s.get("z0", 0.0)
        delay = s.get("delay_s", 0.0)
        r = s["r_ohm"]
        if pieces and _uniform(pieces[-1], z, delay, length, r):
            a = pieces.pop()
            delay += a.delay
            length += a.length
            r += a.resistance
        pieces.append(Line(z, delay, length, r))
    return pieces


def skin_term(f, loss):
    return (1 + 1j) * np.sqrt(f / 1e9) * (math.log(10) / 10) * loss


def series_terms(line, w, skin, tangent):
    z = line.resistance + line.z * (1j * w * line.delay + skin * line.length)
    y = (1j + tangent) * w * line.delay / line.z
    return z, y


def loaded_line(f, pieces, source, load, ac_loss, loss_tan, cancel=None):
    """Cascaded two-port ABCD matrices, scaled by exp(-gamma*l).

    Z and Y below are per complete segment, not per metre. A purely
    resistive via is the gamma=0 case. The matrix scale cancels for Vnear.
    """
    if len(f) * len(pieces) > 6_000_000:
        raise DesignError("频点与截面组合过多。请缩短所选路径或降低每位采样数。")
    w = 2 * np.pi * f
    skin = skin_term(f, ac_loss)
    a, d, scale = 1, 1, 1
    b, c = 0, 0
    for part in pieces:
        check_abort(cancel)
        if not part.delay:
            # Barrel resistance with no silently invented via inductance.
            b, d = b + a * part.resistance, d + c * part.resistance
            continue
        z, y = series_terms(part, w, skin, loss_tan)
        gl = np.sqrt(z * y)
        exp = np.exp(-gl)
        co = (1 + exp * exp) * 0.5
        si = np.divide(-np.expm1(-2 * gl), 2 * gl, out=np.ones_like(gl), where=gl != 0)
        zsi, ysi = z * si, y * si
        a, b, c, d = a * co + b * ysi, a * zsi + b * co, c * co + d * ysi, c * zsi + d * co
        scale = scale * exp
    vt, it = (1, 1 / load) if load > 0 else (0, 1)
    va = a * vt + b * it
    ia = c * vt + d * it
    denominator = va + source * ia
    if not np.all(np.isfinite(denominator)) or np.min(np.abs(denominator)) < 1e-14:
        raise DesignError("传输线边界条件病态，请检查端接及损耗参数")
    return va / denominator, (vt * scale) / denominator


def _passive_network(f, packet, v, cancel):
    from .rf_view import passivity
    from .touchstone import read_network

    check_abort(cancel)
    network = read_network(packet, cancel)
    notes = list(network.notes)
    original = network
    ports = [0, 1]
    if network.nports == 4 and network.order:
        ports = [i for i, k in enumerate(network.order) if k.startswith("D")]
        if len(ports) != 2:
            raise DesignError("混模文件需要两个差模端口")
        notes.append("使用文件指定的两个差模端口，按原定顺序传输。共模端接匹配。")
    elif network.nports == 4:
        pairs = [(0, 1), (2, 3)] if v["pin_order"] == "12" else [(0, 2), (1, 3)]
        network = network.mixed(pairs)
        notes.append("使用四端口的差模子矩阵。共模端口接其参考阻抗，未另加板上差分偏斜。")
    elif network.nports != 2 or network.order:
        raise DesignError("眼图需要完整的双端口或四端口 Touchstone 文件")
    freq = np.asarray(network.frequency, dtype=float)
    if len(freq) < 3:
        raise DesignError("通道频率点太少，至少需要 3 个不同频点")
    rate = v["rate"]
    if freq[-1] < 0.5 * rate or freq[0] > 0.25 * rate:
        raise DesignError("通道频段应至少覆盖码率的 1/4 到 1/2，请选择相符的码率或网络文件")
    if freq[-1] < max(rate * 1.5, 0.6 / v["edge"]):
        notes.append("文件带宽不足以覆盖主要边沿频谱。频带之外按零传输处理，眼宽受带宽限制。")
    check_abort(cancel)
    s = network.s[:, ports, :][:, :, ports]
    z1, z2 = map(float, network.z0[ports])
    details = dict(
        network=dict(
            name=original.name,
            sha256=original.sha256,
            points=len(freq),
            port_count=original.nports,
            frequency_hz=[float(freq[0]), float(freq[-1])],
            z0_ohm=[z1, z2] if not network.placeholder else None,
            calibration_line=network.placeholder,
            ports=[network.labels[i] for i in ports],
            deembedded=False,
        )
    )
    notes.append(
        f"网络 {original.name}，{len(freq)} 个频点，端口 {network.labels[ports[0]]} → {network.labels[ports[1]]}。"
    )
    if not (z1 > 0 and z2 > 0):
        raise DesignError("通道端口的参考阻抗需为正数")
    if network.placeholder:
        notes.append("校准线的参考阻抗随频率变化，不做功率波无源性判定。")
    else:
        # Check all supplied ports before projecting to the differential
        # channel. A passive-looking submatrix can hide common-mode gain.
        quality = passivity(original, cancel)
        details["network"].update(quality)
        if quality["max_singular_value"] > 1.1:
            raise DesignError("检测到明显的有源增益，当前通道只支持无源互连")
        if quality["nonpassive_points"]:
            notes.append("文件在部分频点不满足无源性。请检查校准、测量误差和网络类型。")
    if len(freq) > 5 and np.max(np.diff(freq)) > 0.25 * rate:
        notes.append("频率间隔较大，可能漏掉谐振或造成延时混叠。")
    # Estimate the propagation delay using adjacent phases well inside the
    # passband. Remove and restore this delay around complex interpolation.
    h = s[:, 1, 0]
    phase = np.angle(h[1:] * np.conj(h[:-1]))
    weights = np.minimum(np.abs(h[1:]), np.abs(h[:-1]))
    good = weights >= max(float(weights.max()) * 0.1, 1e-8)
    if not np.any(good):
        raise DesignError("通道在文件频段内没有有效的正向传输")
    delay = float(np.median(-phase[good] / (2 * np.pi * np.diff(freq)[good])))
    if v["delay_override"] > 0:
        delay = v["delay_override"]
        notes.append("按手动输入的传播时间补偿相位并对齐眼图。")
    elif delay < 0 or np.max(np.abs(phase[good])) > 0.97 * np.pi:
        raise DesignError("相邻频点的相位使延时不确定，请加密频率采样或手动输入传播时间")
    if freq[0] > 0:
        notes.append("文件没有直流点。用首个频点去传播相位后的实部补直流，低频与基线需复核。")
    if f[-1] > freq[-1]:
        notes.append("文件最高频率前 10% 使用半余弦渐降，频带外不延拓。")
        taper = np.clip((f - freq[-1] * 0.90) / (freq[-1] * 0.10), 0, 1)
        weight = 0.5 * (1 + np.cos(np.pi * taper))
    else:
        weight = 1

    def interp(i, j):
        data = s[:, i, j]
        dt = delay if i != j else 0.0
        data = data * np.exp(2j * np.pi * dt * freq)
        grid = freq
        if freq[0] > 0:
            data = np.r_[data[0].real, data]
            grid = np.r_[0.0, grid]
        value = np.interp(f, grid, data) * weight
        return value * np.exp(-2j * np.pi * dt * f)

    # Convert power-normalized S parameters to terminal voltages. Solve the
    # two reflection equations without dropping reverse transmission S12.
    gs = (v["rs"] - z1) / (v["rs"] + z1)
    gl = (v["rl"] - z2) / (v["rl"] + z2)
    a, b, c, d = interp(0, 0), interp(0, 1), interp(1, 0), interp(1, 1)
    if network.placeholder:
        notes.append(
            "文件声明的端口值为占位。原校准线匹配，直接使用 S21 和 S11 乘以半幅开路源。忽略手填端接，不换算电流或真实参考阻抗。"
        )
        return Response(
            (1 + a) * 0.5, c * 0.5, delay, 0.0, "校准线匹配", notes, placeholder=True, details=details
        )
    out = 1 - d * gl
    back = a * out + b * c * gl
    den = out - gs * back
    if np.min(np.abs(den)) < 1e-8:
        raise DesignError("网络在当前端接下近似奇异，请检查参考阻抗、无源性和端接")
    launch = (z1 / (v["rs"] + z1)) / den
    near = (out + back) * launch
    far = math.sqrt(z2 / z1) * (1 + gl) * c * launch
    notes.append(
        f"按文件端口平面激励，参考阻抗 {z1:.5g} / {z2:.5g} Ω。未去嵌入，未重复叠加手填线长、阻抗或损耗。"
    )
    return Response(near, far, delay, z1, "Touchstone", notes, details=details)


def response(f, v, cancel=None, project=None):
    routes = v.get("_routes", {})
    rs, rl, skin, tangent = v["rs"], v["rl"], v["ac_loss"], v["tan_d"]
    if v.get("_network") is not None:
        if routes:
            raise DesignError("请选择板图走线或 Touchstone 网络中的一种，避免把通道重复计入")
        return _passive_network(f, v["_network"], v, cancel)
    notes = []
    if skin or tangent:
        notes.append("频变损耗按 1 GHz 导体衰减的平方根模型和恒定损耗角正切估算。未拟合完整宽频材料色散。")
    if routes:
        notes.append("板图路径替代手填线长、阻抗、介电常数和直流电阻，分段级联，过孔只计串联电阻。")
        if set(routes) == {"LINE"}:
            line = routes["LINE"]
            near, far = loaded_line(f, from_route(line), rs, rl, skin, tangent, cancel)
            return Response(near, far, line["delay_s"], line["z0"], "PCB 单线", notes)
        if set(routes) != {"P", "N"}:
            raise DesignError("差分眼图需要同时选择 P、N 两条走线，单线可选通用眼图")
        p, n = routes["P"], routes["N"]
        if p["net"] == n["net"] or p["reference"] != n["reference"]:
            raise DesignError("请选择两个不同信号网络和共同的参考网络")
        if v.get("pair_mode", "auto") != "single":
            from .si_geometry import NoCorridor, geometry
            from .si_pair import _solve

            try:
                parts, records, explanation = geometry(v, project, cancel)
            except NoCorridor as e:
                if v.get("pair_mode") == "coupled" or project.case.settings.precise:
                    raise
                notes.append(str(e) + "   快速估算改用两条独立导线。")
            else:
                if len(parts) * len(f) > 4_000_000:
                    raise DesignError("频点与耦合线段组合过多，请降低每位采样数或缩短路径")
                notes.extend(explanation)
                a, b, c, d = _solve(
                    0.5,
                    -0.5,
                    parts,
                    2 * np.pi * f,
                    rs * 0.5,
                    rl * 0.5,
                    cancel,
                    (skin_term(f, skin), tangent),
                )
                td = sum(
                    seg.second.delay if seg.coupled else 0.5 * (seg.first.delay + seg.second.delay)
                    for seg in parts
                )
                z = 2 * max(records, key=lambda r: r["length_mm"])["odd_ohm"]
                notes.append(
                    "差分激励，源与负载两侧各接一半电阻。用耦合段的奇模延时和其余段的平均延时对齐。"
                )
                return Response(
                    a - b,
                    c - d,
                    td,
                    z,
                    "PCB 耦合线",
                    notes,
                    common=(c + d) * 0.5,
                    details={"coupled_sections": records},
                )
        ap, bp = loaded_line(f, from_route(p), rs * 0.5, rl * 0.5, skin, tangent, cancel)
        an, bn = loaded_line(f, from_route(n), rs * 0.5, rl * 0.5, skin, tangent, cancel)
        notes.append(
            "P、N 按独立分段传输线和两侧对称端接计算，包含各自延时和损耗。未计互耦，紧耦合走线需补充奇偶模或四端口模型。"
        )
        return Response(
            (ap + an) / 2,
            (bp + bn) / 2,
            (p["delay_s"] + n["delay_s"]) / 2,
            p["z0"] + n["z0"],
            "PCB 双线",
            notes,
            (bp - bn) * 0.25,
        )
    length = v["length_mm"] * 0.001
    delay = length * math.sqrt(v["er_eff"]) / C0
    line = Line(v["z0"], delay, length, v["rdc"])
    near, far = loaded_line(f, [line], rs, rl, skin, tangent, cancel)
    return Response(near, far, delay, line.z, "均匀传输线", notes)
