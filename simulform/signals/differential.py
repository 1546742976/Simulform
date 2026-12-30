"""Differential-mode cable fixtures with near and far terminations and receiver checks."""

from __future__ import annotations

import numpy as np

from ..board import DesignError
from . import can
from .edges import changes, edges, edges_at, interp, mark, stable_window, timings
from .report import engineering as eng
from .schema import Field, Model, byte_data, choice, integer
from .serial import GROUP, hex_text, message, serial_results, tran, uart_bits
from .waves import fmt


def bus(v, data, cancel, is_can):
    speed = v["rate"]
    period = 1.0 / speed
    td = v["length"] / v["velocity"]
    if td > 0.9 * period:
        raise DesignError("单程传播延迟接近或超过一位，请缩短线长或降低速率")
    gate = v["edge"]
    if gate >= period * 0.4:
        raise DesignError("转换时间过长，请减小边沿时间或降低速率")
    t0 = 2 * period
    amplitude = v["voltage"]
    rs = v["rs"]
    ack = None
    if is_can:
        bits, ack = can.encode_frame(v["id"], data)
        text = [
            f"Vdrive P 0 {fmt(amplitude)}",
            "Vcmd TX 0 " + edges(0, [(t, 1 - b) for t, b in changes(bits, t0, period)], gate),
            f"Ytx P NEAR TX 0 {fmt(rs)}",
        ]
        if v["ack"] == "yes":
            ta = t0 + ack * period + td
            text += [
                "Vack ACK 0 " + edges(0, [(ta, 1), (ta + period, 0)], gate),
                f"Yack P FAR ACK 0 {fmt(rs)}",
            ]
        title = "经典 CAN · 11 位数据帧"
        notes = [
            "只求差模。显性由电导线性变化的开关驱动，隐性释放，两个端点各有并联终端。对端 ACK 槽可单独驱动。未模拟错误帧、仲裁、位重同步、多节点和共模。",
            "接收端按首次显性边沿同步，依据采样点和显性、隐性门限判断。标准数据帧检查位填充、控制字段、CRC、ACK 及 EOF。",
            "远端 ACK 按发送位周期和单程延时预置，未按接收结果动态撤销。发送端用自己的发送时钟在近端采样 ACK 和前后界定符，核对回程延迟。",
        ]
    else:
        bits = uart_bits(data)
        text = [
            "Vdrive TX 0 "
            + edges(amplitude, [(t, amplitude * (2 * b - 1)) for t, b in changes(bits, t0, period)], gate),
            f"Rtx TX NEAR {fmt(rs)}",
        ]
        title = "RS-485 · 差分串口"
        notes = [
            "双端差模驱动等效为单个差模源，正差分表示逻辑 1。接收端按 8N1 串口解码，协议内容限于字节。未模拟收发换向、共模和多点支线。"
        ]
    near = v["near"] or 1.0e10
    far = v["far"] or 1.0e10
    rwire = max(1e-5, v["length"] * v["wire"] * 0.5)
    text += [
        f"Rn NEAR 0 {fmt(near)}",
        f"Rf FAR 0 {fmt(far)}",
        f"Cn NEAR 0 {fmt(v['cap'])}",
        f"Cf FAR 0 {fmt(v['cap'])}",
        f"Ra NEAR A {fmt(rwire)}",
        f"Rb B FAR {fmt(rwire)}",
        f"Tlink A 0 B 0 Z0={fmt(v['z0'])} TD={fmt(td)}",
    ]
    stop = t0 + (len(bits) + 3) * period + td * 2
    if stop / td > 195000:
        raise DesignError("线长过短或仿真时间过长，请缩短报文或提高波特率")
    step = min(td, period / v["steps"])
    notes.append(
        "无损传输线加两端均分的导线直流电阻和端点差模电容。线长、阻抗、传播速度及端接决定反射。终端为 0 表示不装。"
    )
    c = tran(
        text,
        ["V(NEAR)", "V(FAR)", "I(Ra)", "I(Rf)"],
        title,
        stop,
        step,
        notes,
        cancel,
        profile=v["precision"],
    )
    return c, t0, td, len(bits), ack


def report_line(c, v, td):
    near = v["near"] or 1.0e10
    far = v["far"] or 1.0e10
    wire = v["length"] * v["wire"]
    source = v["rs"]
    steady = v["voltage"] / (1 + source * (1 / near + 1 / (wire + far))) * far / (wire + far)
    maximum = float(c.values["V(FAR)"].max())
    minimum = float(c.values["V(FAR)"].min())
    reflection = (far - v["z0"]) / (far + v["z0"])
    overshoot = max(0.0, maximum - steady)
    c.info["readings"].update(
        {
            "单程传播时间": eng(td, "s"),
            "纯电阻负载反射系数": f"{reflection:+.4f}",
            "远端稳态目标": eng(steady, "V"),
            "远端峰值 / 谷值": eng(maximum, "V") + " / " + eng(minimum, "V"),
            "远端正向过冲": eng(overshoot, "V"),
            "线电流峰值": eng(np.abs(c.values["I(Ra)"]).max(), "A"),
        }
    )
    c.info["measurements"].update(
        flight_s=td,
        overshoot_v=overshoot,
        min_v=minimum,
        max_v=maximum,
        reflection=reflection,
        steady_v=steady,
    )
    c.info["marker_channel"] = "V(FAR)"
    return c


def rs485(v, project, cancel):
    data = byte_data(v["data"], 8)
    c, start, td, _, _ = bus(v, data, cancel, False)
    serial_results(
        c,
        "V(FAR)",
        data,
        -v["threshold"],
        v["threshold"],
        0.0,
        v["rxrate"],
        v["rate"],
        start + 0.5 * v["edge"],
    )
    return report_line(c, v, td)


def can_bus(v, project, cancel):
    payload = byte_data(v["data"], 8, empty=True)
    if v["dominant"] <= v["recessive"]:
        raise DesignError("显性门限应高于隐性门限")
    c, start, td, count, ack_index = bus(v, payload, cancel, True)
    key = "V(FAR)"
    lo, hi = v["recessive"], v["dominant"]
    hits = edges_at(c, key, (lo + hi) * 0.5, True)
    transitions = timings(c, key, lo, hi)
    bits = []
    margins = []
    times = []
    if len(hits):
        first = float(hits[0])
        for i in range(count):
            instant = first + (i + v["sample"] / 100) / v["rxrate"]
            if instant > c.x[-1]:
                break
            value = float(interp(c, key, instant))
            bit = 0 if value >= hi else 1 if value <= lo else None
            margin = max(value - hi, lo - value)
            bits.append(bit)
            time_margin = min(stable_window(transitions, instant, 0.0, c.x[-1])) if bit is not None else 0.0
            times.append(float(time_margin))
            margins.append(margin)
            c.events.append(
                {
                    "time_s": instant,
                    "bit": i,
                    "diff_v": value,
                    "logic": bit if bit is not None else "?",
                    "margin_v": margin,
                    "margin_s": float(time_margin),
                }
            )
    frame = can.parse_frame(bits)
    # A dominant bit at FAR proves only that the far-end driver asserted ACK.
    # Its return wave must reach the sender's own sample point at NEAR. Both
    # surrounding delimiters must be recessive there as well.
    tx_sample = start + (ack_index + v["sample"] / 100) / v["rate"]
    tx_times = tx_sample + np.array([-1, 0, 1]) / v["rate"]
    before, tx_v, after = map(float, interp(c, "V(NEAR)", tx_times))
    tx_ack = tx_v >= hi
    tx_delimiters = before <= lo and after <= lo
    rx_v = None
    rx_sample = None
    if ack_index < len(c.events):
        event = c.events[ack_index]
        rx_v = event["diff_v"]
        rx_sample = event["time_s"]
        event.update(tx_ack_time_s=tx_sample, tx_ack_v=tx_v)
    frame.update(
        rx_ack=frame["ack"],
        rx_ack_v=rx_v,
        rx_ack_time_s=rx_sample,
        tx_ack=tx_ack,
        tx_ack_time_s=tx_sample,
        tx_ack_v=tx_v,
        tx_crc_delimiter_v=before,
        tx_ack_delimiter_v=after,
        tx_delimiters=tx_delimiters,
    )
    frame["ack"] = v["ack"] == "yes" and frame["rx_ack"] and tx_ack and tx_delimiters
    frame["valid"] = frame["valid"] and frame["ack"]
    issues = [frame["error"]] if frame["error"] else []
    if frame["rx_ack"] and v["ack"] != "yes":
        issues.append("未接应答节点，远端却采到显性")
    if frame["rx_ack"] and not tx_ack:
        issues.append("发送端采样时未收到显性 ACK")
    if not tx_delimiters:
        issues.append("发送端 CRC 或 ACK 界定符异常")
    frame["error"] = "、".join(issues)
    ok = frame["valid"] and frame["decoded"] == list(payload) and frame["id"] == v["id"]
    electric = len(bits) == count and min(margins, default=0.0) > 0 and min(times, default=0.0) > 0
    c.info.update(
        measurements={
            **frame,
            "min_margin_v": min(margins, default=None),
            "time_margin_s": min(times, default=None),
        },
        checks={"data": ok, "electrical": electric, "ack": frame["ack"], "crc": frame["crc"]},
        readings={
            "帧内容与回执": mark(ok),
            "接收电平与裕量": mark(electric),
            "标识符": f"0x{frame['id']:03X}" if frame["id"] is not None else "未识别",
            "接收数据": hex_text(frame["decoded"]),
            "去填充 / CRC / 应答": " / ".join(mark(frame[f]) for f in ("stuff", "crc", "ack")),
            "远端 ACK 槽 / 发送端回读": eng(rx_v, "V") + " / " + eng(tx_v, "V"),
            "发送端 ACK 采样时刻": eng(tx_sample, "s", 8),
            "发送端前后界定符": mark(tx_delimiters),
            "帧检查": frame["error"] or "标准数据帧完整",
            "最小电平裕量": eng(min(margins, default=None), "V"),
            "最小采样时间裕量": eng(min(times, default=None), "s"),
        },
    )
    return report_line(c, v, td)


def cable(voltage):
    return {
        "length": Field("线长", 10.0, "m", 0.05, 3000),
        "z0": Field("差分阻抗", 120.0, "Ω", 10.0, 500.0),
        "velocity": Field("传播速度", 2e8, "m/s", 1.0e7, 299792458.0),
        "wire": Field("回路电阻", 0.1, "Ω/m", 0.0, 200.0, tip="一对导线每米的直流电阻之和"),
        "near": Field("近端终端", 120.0, "Ω", 0.0, 1.0e8, tip="设为 0 表示不装终端"),
        "far": Field("远端终端", 120.0, "Ω", 0.0, 1.0e8, tip="设为 0 表示不装终端"),
        "cap": Field("端点电容", 40.0e-12, "F", 1.0e-13, 1.0e-7),
        "voltage": Field("开路差压", voltage, "V", 0.1, 20.0),
        "rs": Field("输出电阻", 30.0, "Ω", 0.5, 5000.0),
        "edge": Field("驱动边沿", 10e-9, "s", 1e-11, 1e-5),
    }


def speeds():
    return {
        "rate": Field("发送速率", 500000.0, "Bd", 1200.0, 1.0e6),
        "rxrate": Field("接收速率", 500000.0, "Bd", 1200.0, 1.5e6),
    }


def resolution():
    return {
        "precision": choice(
            "积分误差", "cable", {"cable": "常规", "cable_fine": "加严复核", "analog": "严格参考（小报文）"}
        ),
        "steps": integer("每位步数", 120, 20, 500, tip="传输线可能进一步缩小时间步长"),
    }


MODELS = {
    "rs485": Model(
        GROUP,
        "RS-485 · 双端终端",
        "差模线缆传输 8N1 报文。试着把远端终端改成 0，查看开路反射。",
        {
            "异步收发": {
                "data": message(),
                **speeds(),
                "threshold": Field("差分门限", 0.2, "V", 0.001, 10.0),
            },
            "线缆与收发器": cable(2.5),
            "求解精度": resolution(),
        },
        rs485,
    ),
    "can": Model(
        GROUP,
        "CAN · 经典标准帧",
        "模拟一帧 11 位标识符的数据。观察线长、终端与采样点对接收的影响。",
        {
            "CAN 数据帧": {
                "id": integer("标识符（十进制）", 291, 0, 2047),
                "data": message(),
                **speeds(),
                "ack": choice("应答节点", "yes", {"yes": "已连接", "no": "断开"}),
            },
            "接收条件": {
                "sample": Field("采样点", 80.0, "%", 1.0, 99.0),
                "dominant": Field("显性门限", 0.9, "V", 0.001, 10.0),
                "recessive": Field("隐性门限", 0.5, "V", 0.0, 10.0),
            },
            "线缆与收发器": cable(3.0),
            "求解精度": resolution(),
        },
        can_bus,
    ),
}
