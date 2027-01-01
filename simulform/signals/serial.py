"""Low-speed interfaces. Decode the solved receive nodes, never the source bit list."""

from __future__ import annotations

import math
from itertools import pairwise

import numpy as np

from .circuit import Analysis, Experiment, simulate
from .edges import changes, edges, edges_at, interp, logic, mark, pulses, slew, stable_window, timings
from .report import engineering as eng
from .route import wire
from .schema import Field, Model, byte_data, choice, integer
from .waves import fmt

GROUP = "常用通信"


def msb(value, n=8):
    return [(value >> i) & 1 for i in range(n - 1, -1, -1)]


def to_byte(bits):
    if any(b is None for b in bits):
        return None
    return sum(int(b) << i for i, b in enumerate(reversed(bits)))


def hex_text(values):
    return " ".join("??" if b is None else f"{b:02X}" for b in values) or "—"


def tran(text, probes, title, stop, step, notes, cancel, profile="analog", routes=None):
    # Observe the actual series branch, not the driver or pull-up current.
    # The middle node separates the R and L drops of the extracted pi network.
    measured = list(probes)
    for key in routes or ():
        measured.extend((f"V({key}_PCB)", f"V({key}_SERIES)", f"I(Rpcb_{key})"))
    exp = Experiment(
        title, "\n".join(text), measured, Analysis(duration=stop, step=step, profile=profile), notes=notes
    )
    capture = simulate(exp, cancel=cancel)
    if routes:
        capture.info["visible"] = probes
    return capture


def _i2c_samples(c, releases, high_time, lo, hi):
    """Pair both threshold crossings inside each intended SCL-high window."""
    start = edges_at(c, "V(SCL)", lo)
    reached = edges_at(c, "V(SCL)", hi)
    windows = [(t, t + high_time) for t in releases]
    first = np.searchsorted(start, windows)
    last = np.searchsorted(reached, windows)
    samples = []
    for (a, b), (j, k) in zip(first, last, strict=True):
        if b == a + 1 and k == j + 1 and start[a] < reached[j]:
            samples.append((start[a], reached[j]))
        else:
            samples.append(None)
    valid = len(start) == len(reached) == len(samples) and None not in samples
    return samples, valid


def _i2c_levels(c, clock_times, data_times, vol, iol):
    """Sample intended lows independently of whether the receiver could decode them."""
    levels = {}
    readings = {}
    for line, times in (("SCL", clock_times), ("SDA", data_times)):
        voltage = float(max(interp(c, f"V({line})", times)))
        current = c.values[f"I(R{line})"]
        peak = float(current.max())
        steady = float(max(np.interp(times, c.x, current)))
        levels[line] = dict(vol_v=voltage, sink_a=peak, low_pullup_a=steady)
        ok = voltage <= vol and peak <= iol
        readings[f"{line} · 低电平 / 上拉峰值"] = f"{eng(voltage, 'V')} / {eng(peak, 'A')}    {mark(ok)}"
    return levels, readings


def i2c(v, project, cancel):
    payload = byte_data(v["data"], 8)
    addr = v["address"]
    ack = v["ack"] == "yes"
    stream = [addr * 2, *payload]
    bits = [b for a in stream for b in (*msb(a), int(not ack))]
    vdd, r, cap, rd = v["vdd"], v["pullup"], v["cap"], v["ron"]
    period = 1 / v["rate"]
    low_time = period * 0.56
    t0 = 2 * period
    rise_expected = math.log(7 / 3) * r * cap
    start = t0 - 0.65 * period
    sda = [(start, 1)]
    scl = []
    for i, b in enumerate(bits):
        t = t0 + i * period
        scl.extend([(t, 1), (t + low_time, 0)])
        sda.append((t + 0.10 * period, 1 - b))
    end = t0 + len(bits) * period
    scl.extend([(end, 1), (end + low_time, 0)])
    sda.extend([(end + 0.1 * period, 1), (end + 1.1 * period, 0)])
    text = [f"VCC vdd 0 {fmt(vdd)}", f".model drain SW(Ron={fmt(rd)} Roff=1e12 Vt=0.5 Vh=0.01)"]
    for key, signal in [("SDA", sda), ("SCL", scl)]:
        driver, net = wire(v, key)
        text += net
        text.extend(
            [
                f"V{key} G{key} 0 " + edges(0, signal, 2e-9),
                f"S{key} {driver} 0 G{key} 0 drain",
                f"R{key} vdd {driver} {fmt(r)}",
                f"C{key} {key} 0 {fmt(cap)}",
            ]
        )
    stop = end + max(3 * period, 6 * r * cap)
    step = min(period / 180, max(2e-10, r * cap / 32))
    step = max(step, stop / 175000)
    c = tran(
        text,
        ["V(SCL)", "V(SDA)", "I(RSDA)", "I(RSCL)"],
        "I²C · 开漏总线",
        stop,
        step,
        [
            "一个主机写入一个 7 位从机，ACK 槽用等效开漏管驱动。两线各自使用相同的总电容、上拉和下拉电阻。未模拟仲裁、时钟拉伸与多主机。",
            "按接收端 30% 和 70% 电平实测总线边沿。检查上升时间、时钟高低时间和数据建立时间。",
            "SCL 在每次释放前采样。SDA 检查起始、每个应为低的位（含 ACK）和停止前。取两线各自最大的低电平。",
            "灌电流按两条上拉支路各自的峰值保守筛查，包含释放尖峰。该值不等于开漏管的瞬态电流。",
        ],
        cancel,
        profile="power_fine" if v.get("_routes") else "analog",
        routes=v.get("_routes"),
    )
    lo, hi = 0.3 * vdd, 0.7 * vdd
    fast = v["rate"] > 100000
    rise_limit, low_min, high_min, su_min = (
        (300e-9, 1.3e-6, 0.6e-6, 100e-9) if fast else (1e-6, 4.7e-6, 4e-6, 250e-9)
    )
    clock = "V(SCL)"
    data = "V(SDA)"
    # Count complete transitions separately. Extra clock edges must not mask missing data edges.
    releases = [t for t, gate in scl if not gate]
    data_pulses = sum(a[1] and not b[1] for a, b in pairwise(sda))
    rises, falls, edge_errors = [], [], []
    for key, expected in ((clock, len(releases)), (data, data_pulses)):
        up, down = slew(c, key, lo, hi), slew(c, key, lo, hi, False)
        if len(up) != expected or len(down) != expected:
            edge_errors.append(f"{key} 完整上升沿 {len(up)}，下降沿 {len(down)}（各应有 {expected} 个）")
        rises.extend(up)
        falls.extend(down)
    measured = max(rises, default=None)
    fall = max(falls, default=None)
    passed = measured is not None and measured <= rise_limit
    samples, complete = _i2c_samples(c, releases, period - low_time, lo, hi)
    ch = timings(c, data, lo, hi)
    low = min(pulses(c, clock, lo, False), default=None)
    high = min(pulses(c, clock, hi), default=None)
    setup = []
    decoded = []
    for i, sample in enumerate(samples[:-1]):
        if sample is None:
            decoded.append(None)
            continue
        before, t = sample
        level = float(interp(c, data, t))
        stable = stable_window(ch, before, 0.0, stop)[0]
        observed = logic(level, lo, hi)
        if logic(float(interp(c, data, before)), lo, hi) != observed or observed is None:
            stable = 0.0
        setup.append(stable)
        decoded.append(observed)
        c.events.append(
            {
                "time_s": float(t),
                "byte": i // 9,
                "slot": "ACK" if i % 9 == 8 else str(7 - i % 9),
                "sda_v": level,
                "logic": "?" if observed is None else observed,
                "setup_s": float(stable),
            }
        )
    octets = [to_byte(decoded[i : i + 8]) for i in range(0, len(decoded) - 8, 9)]
    acks = [d == 0 for d in decoded[8::9]]
    valid_ack = len(acks) == len(stream) and all(acks)
    start_ok = any(interp(c, clock, t) >= hi and t < t0 for t in edges_at(c, data, lo, False))
    stop_ok = any(interp(c, clock, t) >= hi and t > end for t in edges_at(c, data, hi))
    ok = bool(start_ok and stop_ok and complete and octets == stream and valid_ack)
    data_lows = [t0, *(releases[i] for i, bit in enumerate(bits) if not bit), releases[-1]]
    levels, readings = _i2c_levels(c, releases, data_lows, v["vol"], v["iol"])
    vol = max(row["vol_v"] for row in levels.values())
    sink = max(row["sink_a"] for row in levels.values())
    drive_ok = bool(vol <= v["vol"] and sink <= v["iol"])
    timing_ok = bool(
        complete
        and not edge_errors
        and low
        and high
        and low >= low_min
        and high >= high_min
        and setup
        and min(setup) >= su_min
    )
    timing_details = [mark(timing_ok)]
    if not complete:
        timing_details.append("时钟缺少完整上升沿或出现额外跳变")
    timing_details.extend(edge_errors)
    for name, actual, minimum in (
        ("SCL 高", high, high_min),
        ("SCL 低", low, low_min),
        ("数据建立", min(setup, default=None), su_min),
    ):
        if actual is None or actual < minimum:
            timing_details.append(f"{name} {eng(actual, 's')}（下限 {eng(minimum, 's')}）")
    fall_ok = fall is not None and fall <= 300e-9
    electric = bool(passed and drive_ok and timing_ok and fall_ok)
    c.info.update(
        checks={
            "data": ok,
            "rise": bool(passed),
            "timing": timing_ok,
            "sink": drive_ok,
            "electrical": electric,
        },
        measurements=dict(
            rise_s=measured,
            fall_s=fall,
            analytic_rise_s=rise_expected,
            low_s=low,
            high_s=high,
            setup_s=min(setup, default=None),
            sink_a=sink,
            vol_v=vol,
            **levels,
            decoded=octets,
        ),
        readings={
            "报文与应答": mark(ok),
            "电气与时序": mark(electric),
            "时钟与数据建立": "    ".join(timing_details),
            "接收地址 / 方向": f"0x{octets[0] >> 1:02X} / " + ("读" if octets[0] & 1 else "写")
            if octets and octets[0] is not None
            else "未识别",
            "接收数据": hex_text(octets[1:]),
            "从机应答": "全部 ACK" if valid_ack else "NACK 或未识别",
            "30% → 70% 上升": eng(measured, "s") + "  /  " + eng(rise_limit, "s") + "    " + mark(passed),
            "RC 理论上升时间": eng(rise_expected, "s"),
            "70% → 30% 下降": eng(fall, "s") + "  /  300 ns    " + mark(fall_ok),
            "最短时钟高 / 低": eng(high, "s") + " / " + eng(low, "s"),
            "最短数据建立": eng(min(setup, default=None), "s"),
            "低电平 / 灌电流": eng(vol, "V") + " / " + eng(sink, "A") + "    " + mark(drive_ok),
            "低电平 / 上拉峰值上限": eng(v["vol"], "V") + " / " + eng(v["iol"], "A"),
            **readings,
            "低电平时上拉电流 SCL / SDA": " / ".join(
                eng(row["low_pullup_a"], "A") for row in levels.values()
            ),
        },
    )
    c.info["marker_channel"] = "V(SDA)"
    return c


def uart_bits(data):
    return [b for value in data for b in (0, *reversed(msb(value)), 1)]


def uart_decode(c, key, payload, lo, hi, cut, rate):
    """Detect the next idle-to-start crossing and majority-vote samples 7, 8 and 9."""
    period = 1 / rate
    hits = edges_at(c, key, cut, False)
    transitions = timings(c, key, lo, hi)
    decoded = []
    stop_ok = True
    levels_ok = True
    last = 0.0
    margins = []
    for j in range(len(payload)):
        idx = np.searchsorted(hits, last)
        if idx >= len(hits):
            stop_ok = False
            levels_ok = False
            break
        t0 = float(hits[idx])
        frame = []
        for i in range(10):
            sample = t0 + (i + 0.5) * period
            times = sample + np.array([-1, 0, 1]) * period / 16
            if times[-1] > c.x[-1]:
                stop_ok = False
                levels_ok = False
                break
            triplet = interp(c, key, times)
            logic_values = [logic(v, lo, hi) for v in triplet]
            bit = 1 if logic_values.count(1) >= 2 else 0 if logic_values.count(0) >= 2 else None
            stable = len(set(logic_values)) == 1 and bit is not None
            frame.append(bit)
            levels_ok = levels_ok and stable
            margin = (
                float(min(stable_window(transitions, sample, 0.0, c.x[-1])) - period / 16)
                if stable
                else 0.0
            )
            margins.append(margin)
            c.events.append(
                {
                    "time_s": sample,
                    "byte": j,
                    "slot": "start" if i == 0 else "stop" if i == 9 else str(i - 1),
                    "value_v": float(triplet[1]),
                    "logic": "?" if bit is None else bit,
                    "margin_s": margin,
                }
            )
        if len(frame) < 10:
            break
        stop_ok = stop_ok and frame[0] == 0 and frame[9] == 1
        decoded.append(to_byte(frame[1:9][::-1]))
        last = t0 + 9.6 * period
    ok = stop_ok and decoded == list(payload)
    margin = min(margins, default=0.0)
    return dict(data=ok, frames=stop_ok, levels=levels_ok, margin_s=margin, decoded=decoded)


def serial_results(c, key, payload, lo, hi, cut, rate, tx, first):
    d = uart_decode(c, key, payload, lo, hi, cut, rate)
    hits = edges_at(c, key, cut, False)
    delay = float(hits[0] - first) if len(hits) else None
    electric = bool(d["levels"] and d["margin_s"] > 0)
    c.info.update(
        measurements={**d, "propagation_s": delay},
        checks={"data": d["data"], "electrical": electric, "framing": d["frames"]},
        readings={
            "报文与帧格式": mark(d["data"]),
            "采样电平与裕量": mark(electric),
            "发送数据": hex_text(payload),
            "解码结果": hex_text(d["decoded"]),
            "起始位 / 停止位": mark(d["frames"]),
            "最小采样时间裕量": eng(d["margin_s"], "s"),
            "首个边沿延迟": eng(delay, "s"),
            "收发速率偏差": eng((rate / tx - 1) * 100, "%"),
        },
    )
    c.info["marker_channel"] = key
    return c


def rc_pair(key, initial, events, v):
    driver, net = wire(v, key)
    return [
        *net,
        f"V{key} {key}_TX 0 " + edges(initial, events, v["edge"]),
        f"R{key} {key}_TX {driver} {fmt(v['rs'])}",
        f"C{key} {key} 0 {fmt(v['cap'])}",
    ]


def uart(v, project, cancel):
    data = byte_data(v["data"], 16)
    bits = uart_bits(data)
    vdd = v["vdd"]
    period = 1 / v["rate"]
    start = 1.5 * period
    text = rc_pair("RX", vdd, [(t, vdd * b) for t, b in changes(bits, start, period)], v)
    stop = start + (len(bits) + 3) * period
    c = tran(
        text,
        ["V(RX_TX)", "V(RX)", "I(RRX)"],
        "UART · 8N1",
        stop,
        period / v["steps"],
        [
            "单端点对点、低起始位、8 位数据、低位先发、无校验、1 停止位。接收端按下降沿同步，在每位中心及前后各 1/16 位做三点多数表决。",
            "驱动电阻和总负载电容为集中模型。采样电压低于 30% 判 0，高于 70% 判 1。输入迟滞、时钟抖动和噪声未建模。",
        ],
        cancel,
        profile="power_fine" if v.get("_routes") else "analog",
        routes=v.get("_routes"),
    )
    return serial_results(
        c, "V(RX)", data, 0.3 * vdd, 0.7 * vdd, 0.5 * vdd, v["rxrate"], v["rate"], start + 0.5 * v["edge"]
    )


def _spi_levels(c, vdd, idle, count):
    """Verify every SCK half cycle and the full active-low CS envelope."""
    lo, hi = 0.3 * vdd, 0.7 * vdd
    mid = 0.5 * vdd
    crossings = np.sort(np.r_[edges_at(c, "V(SCK)", mid), edges_at(c, "V(SCK)", mid, False)])
    clock = c.values["V(SCK)"]
    high = []
    low = []
    for i, span in enumerate(np.split(clock, np.searchsorted(c.x, crossings))):
        if not len(span):
            continue
        if (i + idle) % 2:
            high.append(float(span.max()))
        else:
            low.append(float(span.min()))
    worst_high = min(high, default=None)
    worst_low = max(low, default=None)
    full_clock = (
        len(crossings) == 2 * count
        and len(high) == count + idle
        and len(low) == count + 1 - idle
        and worst_high >= hi
        and worst_low <= lo
    )

    # MOSI can still decode when CPHA=1 and CS misses the leading edge.
    # The select line must stay active over the entire clock train.
    select = c.values["V(CS)"]
    asserted = edges_at(c, "V(CS)", lo, False)
    released = edges_at(c, "V(CS)", lo)
    full_select = bool(
        len(crossings)
        and select[0] >= hi
        and select[-1] >= hi
        and len(asserted) == len(released) == 1
        and asserted[0] <= crossings[0]
        and released[0] >= crossings[-1]
    )
    return full_clock, full_select, worst_high, worst_low


def spi(v, project, cancel):
    data = byte_data(v["data"], 8)
    bits = [b for a in data for b in msb(a)]
    vdd = v["vdd"]
    period = 1 / v["rate"]
    start = 2 * period
    pol, pha = divmod(int(v["mode"]), 2)
    rpol, rpha = divmod(int(v["receive_mode"]), 2)
    clock = []
    lines = []
    for i, b in enumerate(bits):
        t = start + i * period
        clock.extend([(t + 0.5 * period, vdd * (1 - pol)), (t + period, vdd * pol)])
        lines.append((t + pha * 0.5 * period + v["skew"], vdd * b))
    end = start + (len(bits) + 0.75) * period
    text = rc_pair("MOSI", 0, lines, v) + rc_pair("SCK", vdd * pol, clock, {**v, "cap": v["clock_cap"]})
    text += rc_pair("CS", vdd, [(start - 0.6 * period, 0), (end, vdd)], v)
    stop = end + period * 1.5
    c = tran(
        text,
        ["V(SCK)", "V(MOSI)", "V(CS)", "I(RMOSI)"],
        "SPI · 主机写入",
        stop,
        period / v["steps"],
        [
            "片选低有效，最高位先发。发送和接收模式独立可配。接收端按实际 SCK 中点边沿采样 MOSI，按 30% 和 70% 计算稳定区间。只覆盖主机写入。",
            "50% 边沿用于解码。电气检查按模型假设的 30% 与 70% 门限逐个核对 SCK 高低电平，要求 CS 覆盖所有时钟边沿，且在传输前后回到高电平。",
            "建立与保持时间要求取自输入设置，请替换为目标从机手册的数值。",
        ],
        cancel,
        profile="power_fine" if v.get("_routes") else "analog",
        routes=v.get("_routes"),
    )
    clk = edges_at(c, "V(SCK)", 0.5 * vdd, rpol == rpha)
    valid = [t for t in clk if interp(c, "V(CS)", t) < 0.3 * vdd]
    windows = timings(c, "V(MOSI)", 0.3 * vdd, 0.7 * vdd)
    hold = []
    setup = []
    observed = []
    for i, t in enumerate(valid):
        x = float(interp(c, "V(MOSI)", t))
        bit = logic(x, 0.3 * vdd, 0.7 * vdd)
        a, b = stable_window(windows, t, 0.0, stop) if bit is not None else (0.0, 0.0)
        hold.append(float(b))
        setup.append(float(a))
        observed.append(bit)
        c.events.append(
            {
                "time_s": float(t),
                "bit": i,
                "mosi_v": x,
                "value": "?" if bit is None else bit,
                "setup_s": float(a),
                "hold_s": float(b),
            }
        )
    decoded = [to_byte(observed[i : i + 8]) for i in range(0, len(observed) - 7, 8)]
    ok = len(valid) == len(bits) and decoded == list(data)
    mint = min(setup, default=0.0)
    minh = min(hold, default=0.0)
    clock_ok, select_ok, worst_high, worst_low = _spi_levels(c, vdd, pol, len(bits))
    electric = bool(
        clock_ok
        and select_ok
        and len(bits) == len(valid)
        and mint >= v["setup"]
        and minh >= v["hold"]
        and None not in observed
    )
    c.info.update(
        checks={
            "data": ok,
            "electrical": electric,
            "clock_levels": clock_ok,
            "chip_select": select_ok,
            "modes": v["mode"] == v["receive_mode"],
        },
        measurements=dict(
            setup_s=mint,
            hold_s=minh,
            decoded=decoded,
            samples=len(valid),
            worst_clock_high_v=worst_high,
            worst_clock_low_v=worst_low,
        ),
        readings={
            "接收数据": hex_text(decoded),
            "内容比对": mark(ok),
            "时序与采样": mark(electric),
            "时钟各段高低电平": mark(clock_ok),
            "最弱高电平 / 最高低电平": eng(worst_high, "V") + " / " + eng(worst_low, "V"),
            "高低门限 · 70% / 30%": eng(0.7 * vdd, "V") + " / " + eng(0.3 * vdd, "V"),
            "片选覆盖与释放": mark(select_ok),
            "发送 / 接收模式": v["mode"] + " / " + v["receive_mode"],
            "有效时钟边沿": str(len(valid)),
            "最小建立 / 要求": eng(mint, "s") + " / " + eng(v["setup"], "s"),
            "最小保持 / 要求": eng(minh, "s") + " / " + eng(v["hold"], "s"),
            "建立裕量": eng(mint - v["setup"], "s"),
            "保持裕量": eng(minh - v["hold"], "s"),
        },
    )
    c.info["marker_channel"] = "V(MOSI)"
    return c


def line_fields():
    return {
        "vdd": Field("高电平", 3.3, "V", 0.1, 50),
        "edge": Field("输出边沿", 2.0e-9, "s", 1e-12, 0.01, tip="驱动器从 0% 到 100% 的线性斜坡时间"),
        "rs": Field("驱动电阻", 50.0, "Ω", 0.01, 1e7),
        "cap": Field("负载电容", 100.0e-12, "F", 1e-14, 1e-3),
    }


def resolution():
    return integer("每位步数", 160, 32, 1000, tip="每位最少仿真步数。提高该值可复核收敛性。")


def message():
    return Field("数据 HEX", "A5 3C", tip="按十六进制字节输入，例如 55 A3")


MODES = {str(i): f"{i}    CPOL {i // 2}   CPHA {i % 2}" for i in range(4)}
MODELS = {
    "uart": Model(
        GROUP,
        "UART · 串口",
        "比较收发波特率，检查 8N1 数据和停止位。",
        {
            "串口帧": {
                "data": message(),
                "rate": Field("发送波特率", 115200.0, "Bd", 50.0, 10e6),
                "rxrate": Field("接收波特率", 115200.0, "Bd", 50.0, 10e6),
            },
            "电气负载": line_fields(),
            "求解精度": {"steps": resolution()},
        },
        uart,
    ),
    "spi": Model(
        GROUP,
        "SPI · 时钟与数据",
        "测量每个采样沿前后的稳定时间，核对片选窗口内的数据。",
        {
            "数据与时钟": {
                "data": message(),
                "rate": Field("时钟频率", 5.0e6, "Hz", 1000.0, 250e6),
                "mode": choice("发送模式", "0", MODES),
                "receive_mode": choice("接收模式", "0", MODES),
            },
            "时序条件": {
                "skew": Field("数据偏移", 0.0, "s", -1.0, 1.0),
                "setup": Field("要求建立", 8.0e-9, "s", 0.0, 1.0),
                "hold": Field("要求保持", 5.0e-9, "s", 0.0, 1.0),
            },
            "电气负载": {**line_fields(), "clock_cap": Field("时钟电容", 60e-12, "F", 1e-14, 0.001)},
            "求解精度": {"steps": resolution()},
        },
        spi,
    ),
    "i2c": Model(
        GROUP,
        "I²C · 开漏与上拉",
        "分析 7 位写入帧。对照上拉、电容与灌电流，分别检查时序和报文。",
        {
            "写入条件": {
                "address": integer("地址（十进制）", 80, 0, 127),
                "data": Field("写入 HEX", "A5"),
                "rate": Field("时钟频率", 400000.0, "Hz", 1.0e4, 4.0e5),
                "ack": choice("接收应答", "yes", {"yes": "ACK", "no": "NACK"}),
            },
            "总线参数": {
                "vdd": Field("上拉电压", 3.3, "V", 1.0, 5.5),
                "pullup": Field("上拉电阻", 4700.0, "Ω", 10.0, 1e6),
                "cap": Field("总线电容", 100e-12, "F", 1e-12, 50e-9),
                "ron": Field("下拉导通", 30.0, "Ω", 0.1, 2.0e3),
            },
            "器件限制": {
                "vol": Field("低电平上限", 0.4, "V", 0.0, 5.5),
                "iol": Field("最大灌电流", 0.003, "A", 1.0e-6, 0.5),
            },
        },
        i2c,
    ),
}
