"""S-parameter summaries and per-frequency RF readings shared by all RF models."""

from __future__ import annotations

import numpy as np

from ..board import DesignError
from .capture import Capture
from .edges import mark
from .report import engineering as eng
from .schema import check_abort


def _loss(values):
    with np.errstate(divide="ignore"):
        result = -20 * np.log10(np.abs(values))
    return np.where(np.isfinite(result), result, np.nan)


# Apply the same limits to vector CSV values, scalar readings and Smith cursors.
OPEN_TOLERANCE = 1e-14


def return_loss_text(gamma):
    if gamma == 0:
        return "∞ dB"
    if abs(gamma) < 1e-12:
        return "≥ 240 dB（近零）"
    return eng(-20 * np.log10(abs(gamma)), "dB")


def vswr_text(gamma):
    mag = abs(gamma)
    if mag < 1 - OPEN_TOLERANCE:
        return eng((1 + mag) / (1 - mag))
    return "∞" if abs(mag - 1) < 1e-12 else "不适用"


def _delay(freq, s, flight=0.0):
    """Group delay on irregular frequency grids. Do not differentiate through a null."""
    # Unwrap without the known linear phase, then restore its derivative.
    # On measured data only an explicit reference-plane shift is known.
    if flight:
        s = s * np.exp(2j * np.pi * flight * freq)
    out = np.full(freq.shape, np.nan)
    above = np.abs(s) > 1e-8
    edges = np.flatnonzero(np.diff(np.r_[False, above, False]))
    for i, j in edges.reshape(-1, 2):
        if j - i >= 2:
            y = np.unwrap(np.angle(s[i:j]))
            with np.errstate(over="ignore", invalid="ignore", divide="ignore"):
                out[i:j] = flight - np.gradient(y, freq[i:j] * 2 * np.pi)
    out[~np.isfinite(out)] = np.nan
    return out


def rf_points(capture):
    """SI values at displayed frequencies. NaN means unavailable or unbounded."""
    cfg = capture.info["rf"]
    points = dict(frequency_hz=capture.x)
    if key := cfg["reflection"]:
        gamma = capture.values[key]
        points["return_loss_db"] = _loss(gamma)
        mag = np.abs(gamma)
        if cfg["z0"] is not None:
            points["vswr"] = np.divide(
                1 + mag, 1 - mag, out=np.full_like(mag, np.nan), where=mag < 1 - OPEN_TOLERANCE
            )
            z = np.divide(
                (1 + gamma) * cfg["z0"],
                1 - gamma,
                out=np.full_like(gamma, np.nan + 1j * np.nan),
                where=np.abs(1 - gamma) > OPEN_TOLERANCE,
            )
            points.update(r_ohm=z.real, x_ohm=z.imag)
    if key := cfg["transfer"]:
        transfer = capture.values[key]
        points.update(
            insertion_loss_db=_loss(transfer),
            group_delay_s=_delay(capture.x, transfer, cfg.get("phase_delay_s", {}).get(key, 0.0)),
        )
    return points


def _names(net):
    if not net.order:
        if net.nports <= 9:
            tags = [str(k + 1) for k in range(net.nports)]
            return [["S" + a + b for b in tags] for a in tags]
        return [[f"S{i + 1},{j + 1}" for j in range(net.nports)] for i in range(net.nports)]
    pairs = []
    singles = 0
    for item in net.order:
        pair = frozenset(item[1:].split(","))
        if item[0] == "S":
            singles += 1
        elif pair not in pairs:
            pairs.append(pair)
    tags = []
    sn = 0
    for item in net.order:
        if item.startswith("S"):
            sn += 1
            index = sn
        else:
            index = pairs.index(frozenset(item[1:].split(","))) + 1
        tags.append((item[0], str(index)))
    sep = "," if singles > 9 else ""
    return [[f"S{a}{b}{i}{sep}{j}" for b, j in tags] for a, i in tags]


def passivity(net, cancel=None):
    """Check sampled power contraction, not causality or continuous-band stability."""
    worst = -1.0
    pos = 0
    reciprocity = 0.0
    outside = 0
    for k in range(0, len(net.frequency), 1024):
        check_abort(cancel)
        part = net.s[k : k + 1024]
        reciprocal_error = np.abs(part - part.transpose(0, 2, 1))
        reciprocity = max(reciprocity, float(reciprocal_error.max()))
        try:
            sigma = np.linalg.svd(part, compute_uv=False)[:, 0]
        except np.linalg.LinAlgError as e:
            raise DesignError("无法检查多端口能量。请核对输入矩阵的数值范围。") from e
        peak = int(np.argmax(sigma))
        if sigma[peak] > worst:
            worst = float(sigma[peak])
            pos = k + peak
        outside += int(np.count_nonzero(sigma > 1 + 1e-6))
    return dict(
        max_singular_value=worst,
        peak_sigma_hz=float(net.frequency[pos]),
        nonpassive_points=outside,
        reciprocity_peak=reciprocity,
    )


def _finite(x):
    return float(x) if np.isfinite(x) else None


def _reftext(z):
    if np.all(z == z[0]):
        return eng(z[0], "Ω")
    return " / ".join(f"{val:.6g}" for val in z) + " Ω"


def network_capture(
    net, *, engine, monitor=0.0, p=0, q=None, cancel=None, forward=False, flight=0.0, reference_plane=None
):
    """Retain the complete network, default the graph to the selected port pair."""
    check_abort(cancel)
    if not 0 <= p < net.nports or (q is not None and (not 0 <= q < net.nports or q == p)):
        raise DesignError("输入、输出须为不同的有效端口，编号从 1 开始")
    if forward and net.nports != 1:
        raise DesignError("单列传输模式只适用于只存 S21 的 .s1p 文件")
    start = int(net.frequency[0] == 0)
    x = net.frequency[start:]
    if len(x) == 0:
        raise DesignError("网络只有直流点，频率图至少需要一个正频率")
    i = int(np.argmin(np.abs(x - monitor))) if monitor else len(x) // 2
    labels = _names(net)
    if forward:
        labels = [["S12" if net.name.lower().startswith("s12.") else "S21"]]
    refl = labels[p][p] if not forward else None
    transfer = labels[0][0] if forward else labels[q][p] if q is not None else None
    chosen = [k for k in (refl, transfer) if k]
    visible = [name + " " + kind for kind in ("幅值", "相位") for name in chosen]
    values = {k: net.s[start:, a, b] for a, row in enumerate(labels) for b, k in enumerate(row)}
    values = {k: values[k] for k in dict.fromkeys([*chosen, *values])}
    f = float(x[i])
    readings = {"分析频点": eng(f, "Hz", 8)}
    measures = dict(frequency_hz=f)
    checks = {}
    notes = list(net.notes)
    z = None if net.placeholder or forward else float(net.z0[p])
    info = dict(
        engine=engine,
        measurements=measures,
        readings=readings,
        checks=checks,
        warnings=notes,
        visible=visible,
        rf_points=True,
        rf=dict(reflection=refl, transfer=transfer, z0=z, index=i),
    )
    if flight and len(x) > 1 and np.max(np.diff(x)) * flight >= 0.45:
        info["rf"]["flight_s"] = float(flight)
        info["rf"]["phase_delay_s"] = dict.fromkeys(("S12", "S21"), float(flight))
        notes.append(
            "扫频间距相对线长过大。求群延时时先移除已知走线的准静态传播相位，再对剩余相位求导并加回传播延迟。"
            "反射、色散和过孔仍可能混叠，请加密频点复核。"
        )
    if reference_plane is not None:
        # Sij includes BOTH one-way shifts. For Sii the same port occurs
        # twice. Positive de-embedding advances the phase, reducing delay.
        removed_s, original = reference_plane
        delays, anchors = {}, {}
        for a, row in enumerate(labels):
            for b, label in enumerate(row):
                if removed_s[a, b]:
                    delays[label] = -float(removed_s[a, b])
                    # At ±π a tiny rotation error can move the first point
                    # to the opposite branch and shift the whole trace 360°.
                    anchors[label] = float(np.angle(original[start, a, b]))
        info["rf"].update(phase_delay_s=delays, phase_anchor_rad=anchors)
        notes.append(
            "相位和群延时按原采样展开后叠加指定的参考面移动，保留已知的整周变化。"
            "原始测量中欠采样的整周仍无法推断。"
        )
    if net.name:
        info["file"] = dict(name=net.name, sha256=net.sha256)
    if not forward:
        info["touchstone"] = dict(
            ports=net.nports,
            z0=net.z0.tolist(),
            channels=labels,
            labels=list(net.labels),
            order=list(net.order),
            placeholder=net.placeholder,
        )
        if start:
            info["touchstone"]["dc"] = np.stack((net.s[0].real, net.s[0].imag), axis=2).tolist()
            notes.append("原数据含 0 Hz。对数坐标和逐频 CSV 只画正频点，Touchstone 导出保留直流矩阵。")
        if not net.placeholder:
            info["smith"] = dict(channel=refl, z0=z, index=i)
    else:
        notes.append(
            f"该列是独立导出的传输参数 {transfer}。没有其余三项数据，不推算输入阻抗、无源性或完整双端口。"
        )
        if start:
            notes.append("单列传输仅显示正频点，0 Hz 已保留在原始附件中。")
    c = Capture("frequency", x, values, {k: "" for k in values}, info=info)
    if monitor and not np.isclose(f, monitor, rtol=1e-9, atol=1e-12):
        notes.append("分析频点取最接近 " + eng(monitor, "Hz") + " 的实际采样点，未外推或平滑。")
    data = rf_points(c)
    for label, a in data.items():
        measures[label] = _finite(a[i])
    if refl:
        gamma = values[refl][i]
        measures.update(gamma_real=float(gamma.real), gamma_imag=float(gamma.imag))
        readings[f"{refl} · 回波损耗"] = return_loss_text(gamma)
        if z is not None:
            if measures["r_ohm"] is None:
                readings["输入阻抗"] = "开路极限"
            else:
                readings["输入阻抗"] = f"{measures['r_ohm']:.6g} {measures['x_ohm']:+.6g}j Ω"
            readings["驻波比"] = vswr_text(gamma)
    if transfer:
        a = values[transfer]
        transfer_label = "插入损耗"
        if net.order and q is not None and net.order[p][0] != net.order[q][0]:
            transfer_label = "模式转换衰减"
            info["rf"]["mode_conversion"] = True
            notes.append(
                f"{transfer} 是不同模式间的转换。CSV 的 insertion_loss_db 此时表示转换衰减。"
                "测量差模传输 SDD21 需要两对物理端口，激励和接收均选择差模。"
            )
        readings[f"{transfer} · {transfer_label}"] = (
            "∞ dB" if a[i] == 0 else eng(measures["insertion_loss_db"], "dB")
        )
        readings[transfer + " · 群延时"] = eng(measures["group_delay_s"], "s")
        reliable = np.abs(a) > 1e-8
        if known_delay := info["rf"].get("phase_delay_s", {}).get(transfer):
            a = a * np.exp(2j * np.pi * known_delay * x)
        if np.any((np.abs(np.angle(a[1:] * np.conj(a[:-1]))) > 0.9 * np.pi) & reliable[1:] & reliable[:-1]):
            notes.append("有相邻采样点的相位差接近半圈。请缩小扫频间隔，避免群延时混叠。")
        notes.append(
            "群延时按展开相位对角频率的负导数计算。幅值不超过 −160 dB 和孤立点留空，采样过稀时仍可能有整周歧义。"
        )
    if not forward:
        if net.placeholder:
            notes.append("无固定实数参考，读数按波幅比显示，不推算输入阻抗、驻波比和功率波无源性。")
        else:
            quality = passivity(net, cancel)
            measures.update(quality)
            checks["passive"] = not quality["nonpassive_points"]
            readings["采样无源性"] = (
                mark(checks["passive"]) + f"    σmax {quality['max_singular_value']:.6g}"
            )
            readings["互易性最大差 |Sᵢⱼ−Sⱼᵢ|"] = eng(quality["reciprocity_peak"])
            if not checks["passive"]:
                notes.append(
                    f"有 {quality['nonpassive_points']} 个频点的 S 矩阵最大奇异值超过 1.000001。检查有源器件、测量误差和参考阻抗，保留原数值。"
                )
        readings["端口参考阻抗"] = "占位值，见模型说明" if net.placeholder else _reftext(net.z0)
        ports = [f"{i + 1}={v}" for i, v in enumerate(net.labels)]
        readings["激励 → 接收"] = ports[p] + ("  →  " + ports[q] if q is not None else "")
        notes.append(
            "通道编号按矩阵的行、列表示接收和激励。端口次序为 "
            + "，".join(ports)
            + "。其余各端口按当前参考阻抗匹配。"
        )
        if not net.placeholder:
            notes.append(
                "采样无源性按实数参考阻抗下的功率波检验。仅检查给定频点，不判断因果性、稳定性或协议合规。"
            )
    readings["频带 / 正频点"] = eng(x[0], "Hz") + " – " + eng(x[-1], "Hz") + f"   /   {len(x)}"
    if net.name:
        readings["网络文件"] = net.name + " · " + net.sha256[:12]
    return c
