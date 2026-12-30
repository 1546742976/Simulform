"""Two independently clocked firmware images cross-coupled by two RC links."""

from __future__ import annotations

from ..signals.capture import Capture
from ..signals.edges import mark
from ..signals.report import engineering as eng
from ..signals.schema import Field, Model, check_abort, choice
from .feedback import CORES, MODELS, analyze, signals, timing
from .images import TARGETS, firmware
from .plant import RCNode


def run(v, project, cancel):
    end, step = timing(v)
    check_abort(cancel)
    devices, wires, firmware_info = {}, {}, {}
    for who, peer in ("ab", "ba"):
        target = TARGETS[v[who]]
        code, entry, meta = firmware(target, None)
        firmware_info[who.upper()] = meta
        link = who + peer
        trace = v["_routes"].get(link.upper(), {})
        r = v["r_" + link] + trace.get("r_ohm", 0.0)
        c = v["c_" + link] + trace.get("c_f", 0.0)
        node = RCNode(r * c * 1e9, v["low"] / 100, v["high"] / 100, v["open"] not in (link, "both"))
        wires[link] = (node, r, c)
        devices[who] = CORES[target](target, code, entry, node)

    # A barrier separates all writes in [t, t+dt) from the simultaneous
    # receiver updates at t+dt. Neither device can see a future output.
    joined = v["gate"] == "join"
    decision = False if joined else None
    for i, start in enumerate(range(0, end, step)):
        if not i % 64:
            check_abort(cancel)
        stop = min(end, start + step)
        for cpu in devices.values():
            cpu.run_to(stop)
        if joined:
            for n, _, _ in wires.values():
                n.advance(stop)
            # An ideal, sampled Muller C-element. A lone change is held.
            if wires["ab"][0].sense == wires["ba"][0].sense:
                decision = wires["ab"][0].sense
        inputs = {k[1]: n.sample(stop, decision) for k, (n, _, _) in wires.items()}
        for who, level in inputs.items():
            if level is not None:
                devices[who].inject(level)

    values, events, readings, measures, checks, thresholds = {}, [], {}, {}, {}, {}
    readings["输入逻辑"] = "两侧一致时更新" if joined else "交叉直连"
    primary = ["V(C_AB)", "V(C_BA)", "V(A_OUT)", "V(B_OUT)"]
    for link, (node, r, c) in wires.items():
        a, b = link.upper()
        cpu, peer = (devices[k] for k in link)
        peer_log = peer.plant.log
        x, branch = signals(node.log, end, step, node.tau, v["vdd"], r, peer_log)
        out, _, ack = cpu.target.pins
        sense = peer.target.pins[1]
        m, branch_checks, log = analyze(
            node.log, node.tau, end, step, (out, sense, ack), x, branch, node.connected
        )
        for event in log:
            pin = event["pin"]
            if pin == "C":
                event["pin"] = "C_" + a + b
            elif event["action"] in ("输入上升沿", "输入下降沿", "采样遗漏"):
                event["pin"] = b + "." + pin
            else:
                event["pin"] = a + "." + pin
        events.extend(log)
        # A rising edge on this link is handled by the *opposite* CPU.
        ack_ns = next((t for t, kind, level in peer_log if kind == "mark" and level), None)
        stop_ns = next((t for t, kind, level in peer_log if kind == "out" and not level), None)
        seen = m["input_s"]
        ack_s = None if ack_ns is None else ack_ns * 1e-9
        ok = (
            node.connected
            and seen is not None
            and ack_s is not None
            and stop_ns is not None
            and seen <= stop_ns * 1e-9 <= ack_s
            and not node.missed
        )
        label = a + " → " + b
        checks[link] = ok
        checks["sampling_" + link] = branch_checks["sampling"]
        measures[link] = dict(
            sender=cpu.target.part,
            receiver=peer.target.part,
            connected=node.connected,
            charge_s=m["charge_s"],
            input_s=seen,
            response_s=ack_s - seen if ok else None,
            receiver_ack_s=ack_s,
            receiver_cycles=sum(k == "mark" and val for _, k, val in peer_log),
            sender_interrupts=cpu.interrupts,
            sender_pulse_s=m["pulse_s"],
            missed=node.missed,
            step_s=m["step_s"],
            max_step_s=m["max_step_s"],
            r_ohm=r,
            c_f=c,
        )
        desc = measures[link]
        readings[label + " · 接收响应"] = mark(ok) if node.connected else "已断开"
        readings[label + " · 同步采样"] = (
            f"{mark(checks['sampling_' + link])}    步长 {eng(desc['step_s'], 's')} "
            f"/ 上限 {eng(desc['max_step_s'], 's')}    漏采 {node.missed} 次"
        )
        readings[label + " · 引脚"] = f"{a}.{out}   →   {b}.{sense}"
        readings[label + " · 充至高门限"] = eng(m["charge_s"], "s")
        readings[b + " · 输入到响应"] = eng(desc["response_s"], "s")
        readings[b + " · 响应次数"] = str(desc["receiver_cycles"])
        readings[a + " · 固件"] = cpu.target.name + "  ·  " + firmware_info[a]["sha256"][:10]
        for k, dest in {
            "V(OUT)": f"V({a}_OUT)",
            "V(C)": f"V(C_{a}{b})",
            "V(IN)": f"V({b}_IN)",
            "V(ACK)": f"V({a}_ACK)",
            "I(R)": f"I(R_{a}{b})",
        }.items():
            values[dest] = branch[k]
        thresholds["V(C_" + a + b + ")"] = [v["vdd"] * f for f in (node.low, node.high)]
    notes = [
        "两颗演示内核各自运行配套 ELF。A 输出通过 R_AB 和 C_AB 到 B 输入，B 输出经另一条 RC 回到 A。两个输入在同一同步点更新。",
        "每颗芯片读取自己的输入中断，随后拉低自己的输出并置位 ACK。两侧时间常数差别过大时，任一方都可能等不到下一次翻转。",
        "检查仅判断首次双向响应和采样步长。按响应次数和事件检查后续是否停滞。时钟和中断模型仅适用于演示程序。",
    ]
    if joined:
        notes.insert(
            0,
            "理想 C 元件在同步点检查两路比较器。两路同高时同时送高，同低时同时送低，否则保持上一状态。断开作用在芯片输入端。",
        )
    else:
        notes.insert(
            0,
            "每路比较器直接送给对端。先触发的一方会关断自己的输出，可能使对方永远达不到门限。接近同时触发时，请缩短步长验证。",
        )
    if v["_routes"]:
        notes.append("各方向分别计入所选走线的直流电阻和电容，忽略电感和两线耦合。")
    if not all(checks.values()):
        notes.append("连接或采样检查未通过，请查看断线、RC 差异、时长及同步步长。")
    events.sort(key=lambda e: (e["time_s"], e["action"] == "进入中断"))
    return Capture(
        "time",
        x,
        {k: values[k] for k in dict.fromkeys([*primary, *values])},
        {k: "A" if k.startswith("I(") else "V" for k in values},
        info=dict(
            engine="Simulform · 双芯片同步",
            measurements=measures,
            checks=checks,
            images=firmware_info,
            readings=readings,
            warnings=notes,
            thresholds=thresholds,
            visible=primary,
        ),
        events=events,
    )


PARTS = {k: t.name for k, t in TARGETS.items()}
BASE = MODELS["stm32f407"].fields
PAIR = Model(
    "固件联调",
    "双芯片 · 交叉反馈",
    "A 输出经 RC 触发 B 中断，B 输出回到 A。可选等两边同时就绪，或直连观察哪一边停止响应。",
    {
        "芯片和连接": {
            "a": choice("芯片 A", "stm32f407", PARTS),
            "b": choice("芯片 B", "esp32c3", PARTS),
            "gate": choice("输入逻辑", "join", {"join": "两侧就绪再更新", "direct": "交叉直连"}),
            "open": choice(
                "断开输入", "none", {"none": "全部接通", "ab": "A → B", "ba": "B → A", "both": "双向断开"}
            ),
            "vdd": BASE["vdd"],
        },
        "两条 RC 通道": {
            "r_ab": Field("A → B 电阻", 1000.0, "Ω", 1, 1e8),
            "c_ab": Field("A → B 电容", 100e-9, "F", 1e-12, 1e-2),
            "r_ba": Field("B → A 电阻", 1000.0, "Ω", 1, 1e8),
            "c_ba": Field("B → A 电容", 90e-9, "F", 1e-12, 1e-2),
        },
        "门限和同步": {k: BASE[k] for k in ("high", "low", "duration", "dt")},
    },
    run,
)
