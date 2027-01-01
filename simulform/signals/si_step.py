"""Step response by propagating voltage waves through lossless line sections.

A receiver, the source and every intervening joint each scatter once when
hit. Every pulse is a shifted and scaled copy of the finite input ramp.
Resistance is split between section ends. No sampling grid quantizes delays.
"""

from __future__ import annotations

import heapq
import math
from dataclasses import dataclass

import numpy as np

from ..board import DesignError
from .capture import Capture
from .field import C0
from .report import engineering as eng
from .schema import Field, Model, check_abort, choice, integer
from .si_channel import Line, channel_data, from_route, loaded_line


@dataclass
class Steps:
    # time, Vnear, Vfar, Iin, Iout, backwards voltage wave at the near end
    events: np.ndarray
    launch: float
    gamma_s: float
    gamma_l: float
    wavefronts: int

    def times(self, start, rise):
        return np.r_[self.events[:, 0] + start, self.events[:, 0] + start + rise]

    def evaluate(self, t, start, rise):
        return evaluate_ramps(self.events, t, start, rise)


def evaluate_ramps(events, t, start, rise):
    """Superpose sorted finite-rise arrivals using cumulative moments."""
    x = events[:, 0]
    delay = t - start
    left = np.searchsorted(x, delay - rise, side="right")
    right = np.searchsorted(x, delay, side="right")
    zero = np.zeros((1, events.shape[1] - 1))
    amplitudes = np.vstack((zero, np.cumsum(events[:, 1:], axis=0)))
    moments = np.vstack((zero, np.cumsum(x[:, None] * events[:, 1:], axis=0)))
    return (
        amplitudes[left]
        + ((amplitudes[right] - amplitudes[left]) * delay[:, None] - (moments[right] - moments[left]))
        / rise
    ).T


def conductors(pieces):
    lines = []
    boundaries = [0.0]
    for p in pieces:
        if p.delay:
            lines.append(p)
            boundaries[-1] += p.resistance * 0.5
            boundaries.append(p.resistance * 0.5)
        else:
            boundaries[-1] += p.resistance
    if not lines:
        raise DesignError("至少需要一段具有传播时间的传输线")
    return lines, boundaries


def propagate(pieces, rs, rl, horizon, cancel=None, *, observe=None):
    """Solve the causal lattice for a normalized unit step from a Thevenin source."""
    check_abort(cancel)
    lines, r = conductors(pieces)
    first = lines[0].z
    last = lines[-1].z
    zsrc = rs + r[0]
    zend = rl + r[-1]
    gs = (zsrc - first) / (zsrc + first)
    gl = (zend - last) / (zend + last) if math.isfinite(rl) else 1.0
    launch = first / (zsrc + first)
    current = 1 / (zsrc + first)
    events = [(0.0, 1 - rs * current, 0.0, current, 0.0, 0.0)]
    queue = []
    total = 0

    def enqueue(t, index, direction, wave):
        if abs(wave) <= 1e-12:
            return
        if observe is not None:
            # The wave may cross an interior probe before the observation
            # window closes, even if it reaches the next boundary later.
            observe(t, index, direction, wave)
        arrival = t + lines[index].delay
        if arrival <= horizon:
            heapq.heappush(queue, (arrival, index, direction, wave))

    enqueue(0.0, 0, 1, launch)
    while queue:
        t, i, d, amp = heapq.heappop(queue)
        total += 1
        if total % 256 == 0:
            check_abort(cancel)
        if total > 150_000 or len(events) > 35000:
            raise DesignError("路径反射次数过多，请减少观察往返数、缩短边沿或选择较短的均匀走线")
        j = i + d
        if j < 0:
            di = -2 * amp / (zsrc + first)
            events.append((t, -rs * di, 0.0, di, 0.0, amp))
            enqueue(t, i, 1, gs * amp)
        elif j == len(lines):
            di = 2 * amp / (zend + last)
            events.append((t, 0.0, di * rl if math.isfinite(rl) else 2 * amp, 0.0, di, 0.0))
            enqueue(t, i, -1, gl * amp)
        else:
            za = lines[i].z
            zb = lines[j].z
            series = r[max(i, j)]
            den = za + zb + series
            enqueue(t, i, -d, amp * (zb + series - za) / den)
            enqueue(t, j, d, amp * (2 * zb) / den)
    return Steps(np.array(events, dtype=float), launch, gs, gl, total)


def timeline(points, duration):
    axis = np.unique(np.concatenate([np.linspace(0.0, duration, 2401), *points]))
    axis = axis[(axis >= 0) & (axis <= duration)]
    # Different paths may coincide to a few ulps. Never display zero-width
    # glitches produced only by roundoff.
    return axis[np.r_[np.diff(axis) > duration * 1e-13, True]]


def run_tdr(v, project, cancel):
    path = v.get("_routes", {}).get("LINE")
    notes = ["TDR 采用单次线性阶跃，横轴从仿真起点计时。曲线上的 V(BACK) 是源端入射到驱动器的反向电压波。"]
    if path:
        pieces = from_route(path)
        notes.append(
            "按板图分段保留阻抗变化。走线电阻各半分到段首、段尾，过孔仅计串联电阻。忽略高频损耗、支路和焊盘寄生。"
        )
    else:
        length = v["length_mm"] * 0.001
        pieces = [Line(v["z0"], length * math.sqrt(v["er_eff"]) / C0, length)]
        notes.append("手填线路是无损均匀线，源和负载为纯电阻。")
    lines, boundaries = conductors(pieces)
    delay = sum(s.delay for s in lines)
    lead = lines[0].delay
    edge = v["edge"]
    if edge * 1e6 < delay or edge > 500 * delay:
        raise DesignError("上升时间与传播时间相差过大，请检查边沿单位和线长")
    rs = v["rs"]
    rl = {"match": lines[-1].z, "open": math.inf, "short": 0, "resistor": v["rl"]}[v["load"]]
    start = 0.35 * delay + 0.25 * edge
    stop = start + (2 * v["rounds"] + 1.5) * delay + edge
    vm = v["voltage"]
    result = propagate(pieces, rs, rl, stop - start, cancel)
    t = timeline([result.times(start, edge)], stop)
    tx, rx, i1, i2, back = vm * result.evaluate(t, start, edge)
    # The first incident and return intervals are bounded by the *first*
    # impedance discontinuity, even if the far end is much further away.
    arrivals = result.events[result.events[:, 5] != 0, 0]
    first_return = float(arrivals[0]) if len(arrivals) else None
    resolved = bool(edge < 2 * lead)
    reflection = result.gamma_l
    m = dict(
        delay_s=delay,
        round_trip_s=2 * delay,
        first_return_s=first_return,
        edge_s=edge,
        source_gamma=result.gamma_s,
        load_gamma=reflection,
        launch_v=vm * result.launch,
        source_ohm=rs,
        load_ohm=rl if math.isfinite(rl) else None,
        first_z0_ohm=lines[0].z,
        last_z0_ohm=lines[-1].z,
        length_mm=sum(s.length for s in pieces) * 1000,
        rdc_ohm=sum(s.resistance for s in pieces),
        sections=len(lines),
        wavefronts=result.wavefronts,
        peak_reflected_v=float(np.abs(back).max()),
        rx_final_v=float(rx[-1]),
        rx_peak_v=float(np.max(rx)),
    )
    steady = vm / (rs + m["rdc_ohm"] + rl)
    m["dc_load_v"] = steady * rl if math.isfinite(rl) else vm
    m["dc_load_a"] = steady
    m["launch_z_ohm"] = None
    checks = {"edge_resolved": resolved}
    if resolved:
        first = float(start + edge / 2 + lead)
        m["launch_z_ohm"] = float(np.interp(first, t, tx) / np.interp(first, t, i1))
    else:
        notes.append("边沿时间不小于第一段往返时间，源端无法分离初次平台和反射。请减小边沿时间。")
    if abs(result.gamma_s * reflection) > 0.5:
        notes.append("两端失配较大。末次采样可能仍在振荡，直流终值单独给出。")
    load_name = "开路" if math.isinf(rl) else "短路" if rl == 0 else eng(rl, "Ω")
    readings = {
        "负载反射系数": f"{reflection:+.5f}   /   {load_name}",
        "首段测得阻抗": eng(m["launch_z_ohm"], "Ω") if resolved else "平台未分离",
        "单程 / 往返": eng(delay, "s") + "  /  " + eng(delay * 2, "s"),
        "首个回波相对时间": eng(first_return, "s") if first_return is not None else "观察窗内无回波",
        "发射幅度 / 回波峰值": eng(m["launch_v"], "V") + "  /  " + eng(m["peak_reflected_v"], "V"),
        "接收峰值 / 直流终值": eng(m["rx_peak_v"], "V") + "  /  " + eng(m["dc_load_v"], "V"),
        "负载直流电流": eng(m["dc_load_a"], "A"),
        "源反射系数": f"{result.gamma_s:+.5f}",
        "首段 / 末段阻抗": eng(lines[0].z, "Ω") + "  /  " + eng(lines[-1].z, "Ω"),
        "传输线段数": str(len(lines)),
    }
    events = []
    for i, (when, _, _, _, _, wave) in enumerate(result.events):
        if i and not wave:
            continue
        time = float(start + when + edge)
        if time > stop:
            break
        voltage = float(np.interp(time, t, tx))
        amps = float(np.interp(time, t, i1))
        events.append(
            dict(
                time_s=time,
                event="源端阶跃完成" if i == 0 else "回波到达源端",
                input_v=voltage,
                current_a=amps,
                reflected_v=float(wave * vm),
                impedance_ohm=voltage / amps if abs(amps) > vm / (lines[0].z + rs) * 1e-9 else None,
            )
        )
    # Use the same lumped end resistors for the independent frequency sweep.
    stack = []
    for n, piece in enumerate(lines):
        if boundaries[n]:
            stack.append(Line(0, 0, 0, boundaries[n]))
        stack.append(Line(piece.z, piece.delay, piece.length))
    if boundaries[-1]:
        stack.append(Line(0, 0, 0, boundaries[-1]))
    f = np.linspace(0, min(3 / edge, 20 / delay), 513)
    near, far = loaded_line(f, stack, rs, rl, 0.0, 0.0, cancel)
    values = {"V(TX)": tx, "V(RX)": rx, "V(BACK)": back, "I(TX)": i1, "I(RX)": i2}
    return Capture(
        "time",
        t,
        values,
        {k: "A" if k.startswith("I") else "V" for k in values},
        info=dict(
            engine="Simulform · 行波反射",
            channel_response=channel_data(f, far, 2 * near - 1),
            channel_labels=["V(RX) / VS", "Γ"],
            measurements=m,
            readings=readings,
            checks=checks,
            visible=["V(TX)", "V(RX)", "V(BACK)", "I(RX)"],
            warnings=notes,
            focus=[start + 0.5 * edge, start + 2 * delay + 0.5 * edge],
        ),
        events=events,
    )


TDR = Model(
    "高速信号",
    "TDR · 阶跃反射",
    "让阶跃经过一段传输线。切换匹配、开路、短路或真实电阻，比较源端回波和负载电流。",
    {
        "激励与端接": {
            "voltage": Field("阶跃幅度", 1.0, "V", 0.01, 100),
            "edge": Field("全幅上升时间", 100e-12, "s", 1e-13, 1e-5),
            "rs": Field("驱动内阻", 50.0, "Ω", 0.01, 1e5),
            "load": choice(
                "负载类型",
                "open",
                {"match": "匹配末段", "open": "开路", "short": "短路", "resistor": "指定电阻"},
            ),
            "rl": Field("指定电阻", 100.0, "Ω", 0.001, 1e9, tip="仅当负载类型为指定电阻时生效。"),
        },
        "线路与时间窗": {
            "z0": Field("特性阻抗", 50.0, "Ω", 5, 500),
            "er_eff": Field("有效介电常数", 4.0, "", 1, 40),
            "length_mm": Field("线长", 150.0, "mm", 0.01, 1e5),
            "rounds": integer("观察往返数", 4, 1, 20),
        },
    },
    run_tdr,
)
