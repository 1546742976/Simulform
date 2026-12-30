"""Periodic NRZ drive, loaded channel response and finite-record eye measurements."""

from __future__ import annotations

import math

import numpy as np
from scipy.special import ndtr

from ..board import DesignError
from .capture import Capture, crossings
from .report import engineering as eng
from .schema import check_abort
from .si_channel import channel_data, response


def pattern(name):
    """A complete periodic word. Polynomials x^7+x^6+1 and x^9+x^5+1."""
    if name == "alternating":
        return np.tile([0.0, 1.0], 64)
    if name == "runs":
        return np.tile([0.0] * 8 + [1.0] * 8, 8)
    n, tap = (7, 6) if name == "prbs7" else (9, 5)
    data = [1] * n
    while len(data) < (1 << n) - 1:
        data.append(data[-n] ^ data[tap - n])
    return np.array(data, dtype=float)


def source(v, bits, rng):
    """Synthesize sub-sample Gaussian edges directly at the requested instants."""
    n = v["samples"]
    sigma = v["edge"] * v["rate"] * n / 2.5631031310892007
    if v["edge"] * v["rate"] > 4:
        raise DesignError("边沿超过四个位宽，请检查速率和上升时间的单位")
    if v["edge"] * v["rate"] * n < 1:
        raise DesignError("每个边沿不足一个采样间隔。请增加每位采样数或放慢边沿。")
    levels = np.repeat(bits, n)
    transitions = bits - np.roll(bits, 1)
    indices = np.flatnonzero(transitions)
    t = indices.astype(float)
    jitter = v["rj"] * rng.normal(size=len(t))
    jitter += 0.5 * v["sj"] * np.sin(2 * np.pi * v["cycles"] * t / len(bits))
    shifts = jitter * v["rate"]
    if np.max(np.abs(shifts)) >= 0.5:
        raise DesignError("有边沿偏移达到半个位宽，请减小抖动或降低速率")
    # Start with exact NRZ. Replace the ideal step around each transition with
    # its shifted cumulative Gaussian, wrapping both tails into the same period.
    for k, delta in zip(indices, shifts, strict=True):
        i = k * n
        pos = i + n * delta
        radius = math.ceil(8 * sigma + abs(n * delta)) + 1
        sample = np.arange(i - radius, i + radius + 1)
        levels[sample % len(levels)] += transitions[k] * (ndtr((sample - pos) / sigma) - (sample >= i))
    return (levels - 0.5) * v["swing"]


def _knots(eye):
    """Phases of the original receiver samples after aligning the flight time."""
    n = eye["samples_per_ui"]
    offset = (-eye["origin_s"] / eye["ui_s"] * n) % 1
    return (np.arange(n) + offset) / n


def fold(capture, *, probes=False):
    """Two complete UI per row. Preserve raw knots and the decision in probe mode."""
    eye = capture.info["eye"]
    ui = eye["ui_s"]
    starts = eye["origin_s"] + np.arange(eye["count"]) * ui
    if starts[0] < capture.x[0] or starts[-1] + 2 * ui > capture.x[-1] + ui * 1e-8:
        raise DesignError("眼图时间窗超出采样区间")
    y = capture.values[eye["channel"]]
    n = eye["samples_per_ui"]
    if not probes:
        phases = np.linspace(0.0, 2.0, 2 * n + 1)
        return phases, np.interp(starts[:, None] + phases * ui, capture.x, y)
    # Keep the regular cursors, add receiver peaks between them, and give
    # the exact decision instant precedence over floating-point duplicates.
    phase = eye["sample_ui"]
    knots = _knots(eye)
    knots = knots[np.abs(knots * n - np.rint(knots * n)) > 1e-10]
    grid = np.r_[np.arange(n) / n, knots]
    grid = np.sort(np.r_[grid[abs(grid - phase) > 1e-12], phase])
    first = np.interp(starts[:, None] + grid * ui, capture.x, y)
    # Periodic steady state. Reuse each bit's original samples so a voltage
    # exactly on the threshold cannot round to a pass in the next UI.
    second = np.roll(first, -1, axis=0)
    return np.r_[grid, 1 + grid, 2.0], np.column_stack((first, second, np.roll(second[:, 0], -1)))


def opening(c, bits):
    """Contiguous all-bit threshold clearance around the requested sample.

    No percentile clipping. A single wrong bit closes this finite-record eye.
    Horizontal boundaries are interpolated separately for each bit before
    intersecting the valid windows, avoiding interpolation of a lower envelope.
    """
    e = c.info["eye"]
    phase, sample, threshold = e["sample_ui"], e["ui_s"], e["threshold_v"]
    starts = e["origin_s"] + np.arange(len(bits)) * sample
    # Flight time need not land on an ADC sample. Include the original
    # time-domain knots, otherwise a one-sample excursion can disappear
    # between two points on the folded plot.
    phases = np.unique(np.r_[0.0, _knots(e), phase, 1.0])
    center = int(np.searchsorted(phases, phase))
    ys = np.interp(starts[:, None] + phases * sample, c.x, c.values[e["channel"]])
    at = ys[:, center]
    high = at[bits > 0]
    low = at[bits == 0]
    top, bottom = float(high.min()), float(low.max())
    margins = (ys - threshold) * (2 * bits[:, None] - 1)
    wrong = int(np.sum(margins[:, center] <= 0))
    e.update(left_ui=None, right_ui=None, bottom_v=None, top_v=None, height_v=0.0, width_ui=0.0)
    if not wrong:

        def advance(direction):
            boundary = 0.0 if direction < 0 else 1.0
            i = center
            for j in range(center + direction, len(phases) if direction > 0 else -1, direction):
                bad = margins[:, j] <= 0
                if bad.any():
                    a, b = margins[bad, i], margins[bad, j]
                    f = float(np.min(a / (a - b)))
                    return float(phases[i] + f * (phases[j] - phases[i]))
                i = j
            return boundary

        left = advance(-1)
        right = advance(1)
        e.update(
            left_ui=left,
            right_ui=right,
            top_v=top,
            bottom_v=bottom,
            width_ui=right - left,
            height_v=top - bottom,
        )
    return at, dict(
        min_high_v=top,
        max_low_v=bottom,
        min_margin_v=float(margins[:, center].min()),
        spread_v=float(max(np.ptp(high), np.ptp(low))),
        sample_errors=wrong,
        eye_width_s=e["width_ui"] * sample,
        eye_width_ui=e["width_ui"],
        eye_height_v=e["height_v"],
    )


def edge_error(c, bits):
    """Time interval errors of resolved transitions, against the aligned UI clock."""
    e = c.info["eye"]
    ui = e["ui_s"]
    changed = bits - np.roll(bits, 1)
    count = 0
    unexpected = 0
    errors = []
    for direction in (1, -1):
        targets = e["origin_s"] + np.flatnonzero(changed == direction) * ui
        observed = crossings(c.x, c.values[e["channel"]], e["threshold_v"], direction == 1)
        # Use the same half-open interval as the per-edge windows. Count
        # extra crossings on nominally quiet bits and opposite-edge ringing.
        start = e["origin_s"] - 0.5 * ui
        observed = observed[(observed >= start) & (observed < start + len(bits) * ui)]
        a = np.searchsorted(observed, targets - 0.5 * ui)
        b = np.searchsorted(observed, targets + 0.5 * ui)
        ok = b - a == 1
        unexpected += len(observed) - int(np.count_nonzero(b > a))
        count += int(np.count_nonzero(~ok))
        errors.extend(observed[a[ok]] - targets[ok])
    return dict(
        crossings_used=len(errors),
        ambiguous_edges=count,
        unexpected_edges=unexpected,
        jitter_pp_s=float(np.ptp(errors)) if len(errors) > 1 else None,
        jitter_std_s=float(np.std(errors)) if len(errors) > 1 else None,
    )


def db(z):
    return 20 * math.log10(max(1e-15, abs(z)))


def run_eye(v, project, cancel, *, profile):
    check_abort(cancel)
    bits = pattern(v["pattern"])
    n = v["samples"]
    ui = 1 / v["rate"]
    dt = ui / n
    rng = np.random.default_rng(v["seed"])
    tx = source(v, bits, rng)
    # The Nyquist frequency of the symbols need not be an FFT bin (PRBS
    # lengths are odd). Evaluate it explicitly, using the same channel.
    bins = np.fft.rfftfreq(len(tx), dt)
    freq = np.unique(np.r_[bins, 0.5 * v["rate"]])
    use = np.searchsorted(freq, bins)
    k = int(np.searchsorted(freq, 0.5 * v["rate"]))
    channel = response(freq, v, cancel, project)
    check_abort(cancel)
    if not 0 <= channel.delay < 0.45 * len(bits) * ui:
        raise DesignError("传播时间相对码型周期过长，请选较长码型或缩短链路")
    # The drive is periodic and the FFT computes its periodic steady state.
    # Keep an extra UI before the first boundary and two complete UI after
    # the last test bit so that the displayed eye never clamps endpoints.
    origin = ui + channel.delay
    t = dt * np.arange(math.ceil((origin / ui + len(bits) + 1) * n) + 2)
    idx = (np.arange(len(t)) - n) % len(tx)
    spectrum = np.fft.rfft(tx)

    def apply(h):
        return np.fft.irfft(spectrum * h[use], n=len(tx))[idx]

    near = apply(channel.near)
    far = apply(channel.far)
    bias = v["bias"]
    noise = v["noise"] * rng.normal(size=len(tx))[idx]
    values = {"V(TX)": near + bias, "V(RX)": far + bias + noise, "V(SRC)": tx[idx] + bias}
    if channel.common is not None:
        values["V(CM)"] = apply(channel.common)
    if v["noise"]:
        values["V(LINE)"] = far + bias
    if not channel.placeholder:
        values["I(TX)"] = (tx[idx] - near) / v["rs"]
        values["I(RX)"] = far / v["rl"]
    eye = dict(
        channel="V(RX)",
        ui_s=ui,
        origin_s=origin,
        samples_per_ui=n,
        count=len(bits),
        threshold_v=v["threshold"],
        sample_ui=v["phase"] * 0.01,
    )
    checks = {}
    notes = list(channel.notes)
    notes.append(profile.caveat)
    notes.append(
        "周期稳态，眼图按传播时间对齐。取全部测试位的最差值。阈值附近的抖动包括码间干扰。仅检查本次波形，不能据此推断误码率或接口合规。"
    )
    if v["rate"] != profile.rate:
        notes.append("码率已修改，当前为自定义速率，不适用模板标称值。")
    if v["noise"]:
        notes.append("噪声为接收采样点上的加性高斯电压，仅加到 V(RX)，线路电流仍由负载实际电压计算。")
    if v["edge"] * v["rate"] * n < 3:
        notes.append("每个上升沿不到 3 点，建议提高每位采样数后核对收敛。")
    info = dict(
        engine="Simulform · 频域通道",
        eye=eye,
        checks=checks,
        warnings=notes,
        visible=["V(TX)", "V(RX)"],
        thresholds={"V(RX)": [v["threshold"]]},
        focus=[origin, origin + ui],
    )
    info.update(channel.details)
    c = Capture("time", t, values, {key: "V" if key.startswith("V") else "A" for key in values}, info=info)
    samples, m = opening(c, bits)
    m.update(edge_error(c, bits))
    m.update(
        ui_s=ui,
        rate_bps=v["rate"],
        delay_s=channel.delay,
        channel=channel.mode,
        z0_ohm=None if channel.placeholder else channel.impedance,
        symbol_nyquist_hz=0.5 * v["rate"],
        nyquist_gain_db=db(channel.far[k]),
        nyquist_reflection_db=db(channel.reflection[k]),
        word_bits=len(bits),
    )
    if channel.common is not None:
        m["route_skew_s"] = v["_routes"]["N"]["delay_s"] - v["_routes"]["P"]["delay_s"]
        m["peak_common_v"] = float(np.abs(values["V(CM)"]).max())
    if "network" in info and not channel.placeholder:
        checks["passive"] = not info["network"]["nonpassive_points"]
    checks.update(eye=not m["sample_errors"], timing=not m["ambiguous_edges"] and not m["unexpected_edges"])
    if v["min_width"] > 0:
        checks["width"] = m["eye_width_ui"] >= v["min_width"]
    if v["min_height"] > 0:
        checks["height"] = m["eye_height_v"] >= v["min_height"]
    if not checks["eye"]:
        notes.append("采样时刻至少有一位未跨过正确门限。本次眼图判作闭合，不画有效开口。")
    if not checks["timing"]:
        notes.append("在 ±0.5 UI 内有缺失、重复或意外门限穿越。抖动仅统计可唯一对应的边沿。")
    reads = {
        "眼高 / 眼宽": eng(eye["height_v"], "V")
        + "  /  "
        + eng(m["eye_width_s"], "s")
        + f"   ({eye['width_ui']:.3f} UI)",
        "采样错误 / 总位数": f"{m['sample_errors']} / {len(bits)}",
        "采样相位 / 门限": f"{v['phase']:.4g}% UI  /  " + eng(v["threshold"], "V"),
        "最小电压裕量": eng(m["min_margin_v"], "V"),
        "高电平下界 / 低电平上界": eng(m["min_high_v"], "V") + "  /  " + eng(m["max_low_v"], "V"),
        "同电平最大展宽": eng(m["spread_v"], "V"),
        "边沿偏差峰峰值 / 标准差": eng(m["jitter_pp_s"], "s") + "  /  " + eng(m["jitter_std_s"], "s"),
        "可测 / 缺失或重复边沿": f"{m['crossings_used']} / {m['ambiguous_edges']}",
        "多余门限穿越": str(m["unexpected_edges"]),
        "码率 / 位宽": f"{v['rate'] / 1e6:.6g} Mbit/s  /  " + eng(ui, "s"),
        "通道 / 传播时间": channel.mode + "  /  " + eng(channel.delay, "s"),
        "半码率频点": eng(m["symbol_nyquist_hz"], "Hz"),
        "负载 / 开路源": f"{m['nyquist_gain_db']:.3f} dB",
        "输入反射系数": f"{m['nyquist_reflection_db']:.3f} dB",
    }
    if "coupled_sections" in info:
        groups = info["coupled_sections"]
        length = sum(q["length_mm"] for q in groups)
        reads["耦合长度 / 区间数"] = f"{length:.4g} mm  /  {len(groups)} 段"
        reads["最长段差分阻抗"] = eng(channel.impedance, "Ω")
    if "network" in info:
        net = info["network"]
        reads["网络文件 / 端口"] = net["name"] + "   /   " + " → ".join(net["ports"])
        if not channel.placeholder:
            reads["全端口最大奇异值"] = f"{net['max_singular_value']:.8g}"
    if "route_skew_s" in m:
        reads["N − P 延时 / 共模峰值"] = (
            eng(m["route_skew_s"], "s") + "  /  " + eng(m["peak_common_v"], "V")
        )
    if v["min_width"] or v["min_height"]:
        reads["自定眼宽 / 眼高下限"] = f"{v['min_width']:.3g} UI  /  " + eng(v["min_height"], "V")
    max_hz = min(freq[-1], max(v["rate"], 3 / v["edge"]))
    if "network" in info:
        max_hz = min(max_hz, info["network"]["frequency_hz"][-1])
    stop = np.searchsorted(freq, max_hz, side="right") - 1
    count = max(257, min(2049, math.ceil(max_hz * channel.delay * 8)))
    use_response = np.unique(np.r_[np.linspace(0, stop, count, dtype=int), k])
    info.update(
        measurements=m,
        readings=reads,
        profile=profile.name,
        channel_response=channel_data(
            freq[use_response], channel.far[use_response], channel.reflection[use_response]
        ),
        channel_labels=["V(RX) / VS", "Γ"],
    )
    for i, (bit, val) in enumerate(zip(bits, samples, strict=True)):
        c.events.append(
            dict(
                time_s=origin + (i + eye["sample_ui"]) * ui,
                bit=i + 1,
                logic=int(bit),
                input_v=float(val),
                margin_v=float((2 * bit - 1) * (val - v["threshold"])),
            )
        )
    check_abort(cancel)
    return c
